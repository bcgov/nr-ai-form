"""Make calculator input errors visible to the calling model.

MCPServer (mcp 2.x) treats any exception other than ``ToolError`` as a crash
and replies with a generic "Error executing tool X", keeping the message on the
server. The calculators raise ``ValueError`` for bad input (an unsupported
livestock type, a negative count...), and the model needs that message to
correct its arguments, so tools re-raise it as a ``ToolError``.
"""

from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError


@contextmanager
def invalid_input_as_tool_error() -> Iterator[None]:
    try:
        yield
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
