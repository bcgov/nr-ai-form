"""Remote MCP servers for the FormSupportAgent, defined per tenant in its client profile.

A tenant's ClientProfile lists the servers in
``subAgents[formSupportAgent].config.mcpServers``; each entry has the server's
``name`` and the ``url`` of its Streamable HTTP endpoint, and optionally
``requestTimeoutSeconds``, ``allowedTools`` and ``authToken`` (the bearer token
the server requires, kept only in the profile document in Cosmos DB). The entries are validated by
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

import hashlib
import logging
from collections.abc import Mapping
from typing import Any

import httpx
from agent_framework import MCPStreamableHTTPTool
from clientprofiles import (
    LEGACY_MCP_TOOLS_KEY,
    LEGACY_MCP_TOOLS_MESSAGE,
    FormSupportAgentConfig,
    McpServerConfig,
)

logger = logging.getLogger(__name__)

DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS = 30
# The MCP client's own HTTP defaults, for the clients built here to carry a token.
_HTTP_TIMEOUT = httpx.Timeout(30.0, read=300.0)

_ClientKey = tuple[str, str, int, tuple[str, ...] | None, str | None]
_clients: dict[_ClientKey, MCPStreamableHTTPTool] = {}
# HTTP clients created for token-protected servers. MCPStreamableHTTPTool does not
# close a client it is given, so they are closed here on shutdown.
_http_clients: list[httpx.AsyncClient] = []


def _client_key(server: McpServerConfig) -> _ClientKey:
    timeout = server.requestTimeoutSeconds or DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS
    allowed = tuple(server.allowedTools) if server.allowedTools is not None else None
    # A digest, not the token, so the key never holds the secret; a rotated token gets a new client.
    token_id = hashlib.sha256(server.authToken.encode()).hexdigest() if server.authToken else None
    return (server.name, server.url, timeout, allowed, token_id)


def _bearer_http_client(server: McpServerConfig) -> httpx.AsyncClient:
    """An HTTP client that sends the server's bearer token (its profile's authToken) on every request.

    Headers set on the client, unlike the tool's header_provider (which only covers
    tool calls), also reach the initialize and tools/list requests made on connect.
    """
    client = httpx.AsyncClient(
        headers={"Authorization": f"Bearer {server.authToken}"}, follow_redirects=True, timeout=_HTTP_TIMEOUT
    )
    _http_clients.append(client)
    return client


def _server_client(server: McpServerConfig) -> MCPStreamableHTTPTool:
    key = _client_key(server)
    client = _clients.get(key)
    if client is None:
        name, url, timeout, allowed, token_id = key
        client = MCPStreamableHTTPTool(
            name=name,
            url=url,
            load_prompts=False,
            request_timeout=timeout,
            allowed_tools=list(allowed) if allowed is not None else None,
            http_client=_bearer_http_client(server) if token_id else None,
        )
        _clients[key] = client
    return client


def resolve_mcp_servers(client_settings: Mapping[str, Any] | None) -> list[MCPStreamableHTTPTool]:
    """Return the MCP clients for the servers in ``client_settings.config.mcpServers``, in order.

    No servers means no tools. Raises ``ValueError`` for an invalid server list, and
    for the retired ``config.mcpTools`` and ``authTokenEnv`` keys. The clients are not connected yet: call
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
    http_clients = list(_http_clients)
    _http_clients.clear()
    for http_client in http_clients:
        try:
            await http_client.aclose()
        except Exception:
            logger.exception("Failed to close an MCP HTTP client")
