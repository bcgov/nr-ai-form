"""Bearer-token authentication for the remote MCP servers.

When MCP_AUTH_TOKENS is set, every request except ``GET /health`` must carry
``Authorization: Bearer <token>`` with one of its comma-separated tokens; others
get 401. Several tokens let a rotation run without downtime: add the new token,
move the callers over, then drop the old one.

Unset, there is no authentication: for local runs and the docker-compose
stacks, which stay on private networks. Set but empty, or with a token shorter
than MIN_TOKEN_LENGTH, the app refuses to start rather than run unprotected.

The tokens are random shared secrets (e.g. ``openssl rand -hex 32``), not user
credentials: they identify the calling service, such as the FormSupportAgent.
"""

from __future__ import annotations

import hmac
import os

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

TOKENS_ENV = "MCP_AUTH_TOKENS"
MIN_TOKEN_LENGTH = 32
# Liveness probe: says nothing about the tools or the database.
OPEN_PATHS = frozenset({"/health"})


def tokens_from_env() -> list[str] | None:
    """The accepted tokens, or None when authentication is off (MCP_AUTH_TOKENS unset)."""
    raw = os.getenv(TOKENS_ENV)
    if raw is None:
        return None
    tokens = [token.strip() for token in raw.split(",") if token.strip()]
    if not tokens:
        raise ValueError(f"{TOKENS_ENV} is set but holds no token; unset it to turn authentication off.")
    if any(len(token) < MIN_TOKEN_LENGTH for token in tokens):
        raise ValueError(f"Every {TOKENS_ENV} token must be at least {MIN_TOKEN_LENGTH} characters "
                         "(openssl rand -hex 32 makes 64).")
    return tokens


class BearerTokenAuth:
    """ASGI middleware: 401 unless the request has an accepted bearer token."""

    def __init__(self, app: ASGIApp, tokens: list[str]) -> None:
        self.app = app
        self._tokens = [token.encode() for token in tokens]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in OPEN_PATHS or self._authorized(scope):
            await self.app(scope, receive, send)
            return
        response = JSONResponse(
            {"error": "unauthorized", "error_description": "Send Authorization: Bearer <token>."},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer realm="remote-mcp-servers"'},
        )
        await response(scope, receive, send)

    def _authorized(self, scope: Scope) -> bool:
        for name, value in scope["headers"]:
            if name == b"authorization":
                scheme, _, credentials = value.partition(b" ")
                if scheme.lower() != b"bearer":
                    return False
                credentials = credentials.strip()
                # Compare against every token, in constant time, so timing reveals nothing.
                matches = [hmac.compare_digest(credentials, token) for token in self._tokens]
                return any(matches)
        return False
