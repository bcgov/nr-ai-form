import asyncio
import os
import sys

import pytest
from agent_framework import MCPStreamableHTTPTool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from local_mcp import toolregistry
from local_mcp.toolregistry import (
    REMOTE_MCP_SERVERS_URL_ENV,
    close_tool_sets,
    connect_tool_sets,
    resolve_tool_sets,
)


@pytest.fixture(autouse=True)
def fresh_registry(monkeypatch):
    """Each test starts with no shared clients and the default server URL."""
    monkeypatch.delenv(REMOTE_MCP_SERVERS_URL_ENV, raising=False)
    toolregistry._clients.clear()
    yield
    toolregistry._clients.clear()


@pytest.mark.parametrize("names", [None, []])
def test_no_tool_sets_returns_empty(names):
    assert resolve_tool_sets(names) == []


def test_single_tool_set_is_remote_streamable_http_client():
    [tool] = resolve_tool_sets(["FISHING_LICENCE_FEE_CALCULATION_TOOLS"])
    assert isinstance(tool, MCPStreamableHTTPTool)
    assert tool.name == "bc-fishing-licence-fee"
    assert tool.url == "http://localhost:8004/fishing-licence/mcp"
    assert not tool.is_connected


def test_multiple_tool_sets_combined_in_order_without_duplicates():
    tools = resolve_tool_sets([
        "LIVESTOCK_WATER_CONSUMPTION_TOOLS",
        "FISHING_LICENCE_FEE_CALCULATION_TOOLS",
        "LIVESTOCK_WATER_CONSUMPTION_TOOLS",
    ])
    assert [tool.url for tool in tools] == [
        "http://localhost:8004/livestock/mcp",
        "http://localhost:8004/fishing-licence/mcp",
    ]


def test_clients_are_shared_across_agents():
    first = resolve_tool_sets(["LIVESTOCK_WATER_CONSUMPTION_TOOLS"])
    second = resolve_tool_sets(["FISHING_LICENCE_FEE_CALCULATION_TOOLS", "LIVESTOCK_WATER_CONSUMPTION_TOOLS"])
    assert second[1] is first[0]


def test_server_url_from_environment(monkeypatch):
    monkeypatch.setenv(REMOTE_MCP_SERVERS_URL_ENV, "http://remote-mcp-servers:8004/")
    [tool] = resolve_tool_sets(["LIVESTOCK_WATER_CONSUMPTION_TOOLS"])
    assert tool.url == "http://remote-mcp-servers:8004/livestock/mcp"


def test_unknown_tool_set_raises():
    with pytest.raises(ValueError, match="NOT_A_TOOL_SET"):
        resolve_tool_sets(["NOT_A_TOOL_SET"])


def test_string_instead_of_list_raises():
    with pytest.raises(ValueError, match="must be a list"):
        resolve_tool_sets("LIVESTOCK_WATER_CONSUMPTION_TOOLS")


class _FakeTool:
    def __init__(self, connected):
        self.is_connected = connected
        self.connects = 0
        self.closes = 0

    async def connect(self):
        self.connects += 1
        self.is_connected = True

    async def close(self):
        self.closes += 1
        self.is_connected = False


def test_connect_only_connects_disconnected_tools():
    connected, disconnected = _FakeTool(True), _FakeTool(False)
    asyncio.run(connect_tool_sets([connected, disconnected]))
    asyncio.run(connect_tool_sets([connected, disconnected]))
    assert (connected.connects, disconnected.connects) == (0, 1)


def test_close_closes_and_forgets_all_clients():
    tool = _FakeTool(True)
    toolregistry._clients["LIVESTOCK_WATER_CONSUMPTION_TOOLS"] = tool
    asyncio.run(close_tool_sets())
    assert tool.closes == 1
    assert toolregistry._clients == {}
