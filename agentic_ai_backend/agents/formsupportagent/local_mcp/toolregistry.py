"""Registry mapping client-profile tool set names to remote MCP servers.

A tenant's ClientProfile selects tool sets by name via
``subAgents[formSupportAgent].config.mcpTools``. Each tool set is a remote MCP
server reached over Streamable HTTP; the servers live in ``remote_mcp_servers/``
at the repo root. To add a tool set, add its server there and its entry here.

One MCP client per tool set is shared by every FormSupportAgent in the process.
Agents are cached and evicted per tenant and step; owning the connections here
instead means an evicted agent never leaks one. A client connects on first use
(``connect_tool_sets``) and is closed when the server shuts down
(``close_tool_sets``).
"""

from __future__ import annotations

import logging
import os

from agent_framework import MCPStreamableHTTPTool

logger = logging.getLogger(__name__)

REMOTE_MCP_SERVERS_URL_ENV = "REMOTE_MCP_SERVERS_URL"
DEFAULT_REMOTE_MCP_SERVERS_URL = "http://localhost:8004"
MCP_REQUEST_TIMEOUT_SECONDS = 30

# Tool set name -> (MCP server name, endpoint path on the remote MCP servers host).
TOOL_SETS: dict[str, tuple[str, str]] = {
    "LIVESTOCK_WATER_CONSUMPTION_TOOLS": ("livestock-water-consumption", "/livestock/mcp"),
    "FISHING_LICENCE_FEE_CALCULATION_TOOLS": ("bc-fishing-licence-fee", "/fishing-licence/mcp"),
}

_clients: dict[str, MCPStreamableHTTPTool] = {}


def tool_set_url(tool_set_name: str) -> str:
    base_url = os.getenv(REMOTE_MCP_SERVERS_URL_ENV) or DEFAULT_REMOTE_MCP_SERVERS_URL
    return f"{base_url.rstrip('/')}{TOOL_SETS[tool_set_name][1]}"


def _tool_set_client(tool_set_name: str) -> MCPStreamableHTTPTool:
    client = _clients.get(tool_set_name)
    if client is None:
        client = MCPStreamableHTTPTool(
            name=TOOL_SETS[tool_set_name][0],
            url=tool_set_url(tool_set_name),
            load_prompts=False,
            request_timeout=MCP_REQUEST_TIMEOUT_SECONDS,
        )
        _clients[tool_set_name] = client
    return client


def resolve_tool_sets(tool_set_names: list[str] | None) -> list[MCPStreamableHTTPTool]:
    """Return the MCP clients for the named tool sets, in order, without duplicates.

    The clients are not connected yet: call ``connect_tool_sets`` before running the agent.
    """
    if isinstance(tool_set_names, str):
        raise ValueError("client_settings.config.mcpTools must be a list of tool set names.")

    unknown = [name for name in tool_set_names or [] if name not in TOOL_SETS]
    if unknown:
        raise ValueError(
            f"Unknown tool set(s) in client_settings.config.mcpTools: {', '.join(unknown)}. "
            f"Supported: {', '.join(TOOL_SETS)}."
        )

    return [_tool_set_client(name) for name in dict.fromkeys(tool_set_names or [])]


async def connect_tool_sets(tools: list[MCPStreamableHTTPTool]) -> None:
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


async def close_tool_sets() -> None:
    """Close every client opened in this process. Call on server shutdown."""
    clients = list(_clients.values())
    _clients.clear()
    for client in clients:
        try:
            await client.close()
        except Exception:
            logger.exception("Failed to close MCP client %s", client.name)
