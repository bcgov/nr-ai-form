"""Remote MCP servers for the FormSupportAgent, defined per tenant in its client profile.

A tenant's ClientProfile lists the servers in
``subAgents[formSupportAgent].config.mcpServers``; each entry has the server's
``name`` and the ``url`` of its Streamable HTTP endpoint, and optionally
``requestTimeoutSeconds`` and ``allowedTools``. The entries are validated by
``clientprofiles.McpServerConfig``. Nothing about the servers is hard-coded
here: to give a tenant tools, add its server to the profile.

One MCP client per distinct server definition (name, url, timeout, allowed
tools) is shared by every FormSupportAgent in the process. Agents are cached
and evicted per tenant and step; owning the connections here instead means an
evicted agent never leaks one. A client connects on first use
(``connect_mcp_servers``) and is closed when the server shuts down
(``close_mcp_servers``). A definition that changes gets a new client; the old
one stays open until shutdown.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from agent_framework import MCPStreamableHTTPTool
from clientprofiles import (
    LEGACY_MCP_TOOLS_KEY,
    LEGACY_MCP_TOOLS_MESSAGE,
    FormSupportAgentConfig,
    McpServerConfig,
)

logger = logging.getLogger(__name__)

DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS = 30

_ClientKey = tuple[str, str, int, tuple[str, ...] | None]
_clients: dict[_ClientKey, MCPStreamableHTTPTool] = {}


def _client_key(server: McpServerConfig) -> _ClientKey:
    timeout = server.requestTimeoutSeconds or DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS
    allowed = tuple(server.allowedTools) if server.allowedTools is not None else None
    return (server.name, server.url, timeout, allowed)


def _server_client(server: McpServerConfig) -> MCPStreamableHTTPTool:
    key = _client_key(server)
    client = _clients.get(key)
    if client is None:
        name, url, timeout, allowed = key
        client = MCPStreamableHTTPTool(
            name=name,
            url=url,
            load_prompts=False,
            request_timeout=timeout,
            allowed_tools=list(allowed) if allowed is not None else None,
        )
        _clients[key] = client
    return client


def resolve_mcp_servers(client_settings: Mapping[str, Any] | None) -> list[MCPStreamableHTTPTool]:
    """Return the MCP clients for the servers in ``client_settings.config.mcpServers``, in order.

    No servers means no tools. Raises ``ValueError`` for an invalid server list, and
    for the retired ``config.mcpTools`` key. The clients are not connected yet: call
    ``connect_mcp_servers`` before running the agent.
    """
    config = (client_settings or {}).get("config") or {}
    if config.get(LEGACY_MCP_TOOLS_KEY) is not None:
        raise ValueError(LEGACY_MCP_TOOLS_MESSAGE)

    raw_servers = config.get("mcpServers") or []
    if not isinstance(raw_servers, list):
        raise ValueError("client_settings.config.mcpServers must be a list of MCP servers.")

    servers = FormSupportAgentConfig.model_validate({"mcpServers": raw_servers}).mcpServers
    return [_server_client(server) for server in servers]


async def connect_mcp_servers(tools: list[MCPStreamableHTTPTool]) -> None:
    """Connect the clients that are not connected yet; cheap once they are.

    Connecting here, not lazily inside the agent's run, keeps the connection out
    of the agent's own exit stack, which a cached agent never closes. A failed
    connect raises, and the next request tries again.
    """
    for tool in tools:
        if not tool.is_connected:
            try:
                await tool.connect()
            except Exception as exc:
                cause = _root_cause(exc)
                raise RuntimeError(
                    f"Cannot connect to remote MCP server '{tool.name}' at {tool.url}: "
                    f"{type(cause).__name__}: {cause}"
                ) from exc


def _root_cause(exc: BaseException) -> BaseException:
    """Unwrap the task-group exception groups the MCP transport raises on connect failures."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


async def close_mcp_servers() -> None:
    """Close every client opened in this process. Call on server shutdown."""
    clients = list(_clients.values())
    _clients.clear()
    for client in clients:
        try:
            await client.close()
        except Exception:
            logger.exception("Failed to close MCP client %s", client.name)
