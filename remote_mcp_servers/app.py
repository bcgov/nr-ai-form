"""Remote MCP servers for the NR AI Form agents, served over Streamable HTTP.

Each tool set is its own MCP server, mounted under one ASGI app:

    /livestock/mcp             LIVESTOCK_WATER_CONSUMPTION_TOOLS
    /fishing-licence/mcp       FISHING_LICENCE_FEE_CALCULATION_TOOLS
    /bc-agriculture-calc/mcp   parcel irrigation water demand (needs the bcwatercalc
                               database; its own readiness probe is
                               /bc-agriculture-calc/health)
    /health                    liveness probe

With MCP_AUTH_TOKENS set, every path but /health needs "Authorization: Bearer
<token>" (bearer_auth.py); unset, there is no authentication.

The servers run stateless with JSON responses: every request stands alone, so
replicas can scale out behind a load balancer with no session affinity, and a
restart does not invalidate clients. No tool needs per-session state.

Run locally:  uv run python app.py
"""

from __future__ import annotations

import contextlib
import logging
import os
from collections.abc import AsyncIterator

from dotenv import load_dotenv
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from bc_agriculture_calc.server import mcp as bc_agriculture_calc_mcp
from bearer_auth import BearerTokenAuth, tokens_from_env
from fishing_licence.server import mcp as fishing_licence_mcp
from livestock.server import mcp as livestock_mcp

load_dotenv()

# Stateless mode opens and terminates a transport per request, and the SDK logs
# "Terminating session: None" at INFO for each one.
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8004

# Mount prefix -> MCP server. The MCP endpoint of each is "<prefix>/mcp".
MCP_SERVERS: dict[str, MCPServer] = {
    "/livestock": livestock_mcp,
    "/fishing-licence": fishing_licence_mcp,
    "/bc-agriculture-calc": bc_agriculture_calc_mcp,
}


def _transport_security(host: str) -> TransportSecuritySettings | None:
    """Host-header allowlist (DNS rebinding protection) from MCP_ALLOWED_HOSTS.

    Unset: the SDK default applies - protection is on (localhost only) when bound
    to a loopback address, and off when bound to 0.0.0.0, as in a container
    behind private ingress. Set it to a comma-separated list of Host values,
    e.g. "remote-mcp-servers:8004,localhost:*", to enforce an allowlist anywhere.
    """
    allowed_hosts = [h.strip() for h in os.getenv("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if not allowed_hosts:
        return None
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        # Server-to-server calls send no Origin header, which is always accepted.
        allowed_origins=[],
    )


async def health(_: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "healthy",
            "servers": {server.name: f"{prefix}/mcp" for prefix, server in MCP_SERVERS.items()},
        }
    )


def create_app(host: str = DEFAULT_HOST) -> Starlette:
    """Build the ASGI app. Call once per process: each call creates new session managers."""
    transport_security = _transport_security(host)
    tokens = tokens_from_env()  # raises if MCP_AUTH_TOKENS is set but unusable
    routes: list[Route | Mount] = [Route("/health", health, methods=["GET"])]
    for prefix, server in MCP_SERVERS.items():
        routes.append(
            Mount(
                prefix,
                app=server.streamable_http_app(
                    streamable_http_path="/mcp",
                    stateless_http=True,
                    json_response=True,
                    transport_security=transport_security,
                    host=host,
                ),
            )
        )

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        # Starlette does not run the lifespans of mounted apps, so start each
        # server's session manager here.
        async with contextlib.AsyncExitStack() as stack:
            for server in MCP_SERVERS.values():
                await stack.enter_async_context(server.session_manager.run())
            yield

    middleware = [Middleware(BearerTokenAuth, tokens=tokens)] if tokens else []
    return Starlette(routes=routes, lifespan=lifespan, middleware=middleware)


def main() -> None:
    import uvicorn

    host = os.getenv("HOST", DEFAULT_HOST)
    port = int(os.getenv("PORT", str(DEFAULT_PORT)))

    print(f"Starting remote MCP servers on {host}:{port}")
    for prefix, server in MCP_SERVERS.items():
        print(f"  {server.name}: http://{host}:{port}{prefix}/mcp")
    print(f"  health: http://{host}:{port}/health")
    tokens = tokens_from_env()
    print(f"  auth: bearer token required ({len(tokens)} accepted)" if tokens else "  auth: off (MCP_AUTH_TOKENS unset)")

    uvicorn.run(create_app(host), host=host, port=port, log_level=os.getenv("LOG_LEVEL", "info"))


if __name__ == "__main__":
    main()
