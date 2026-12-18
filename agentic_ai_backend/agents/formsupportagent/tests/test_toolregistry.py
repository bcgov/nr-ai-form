import asyncio
import json
import os
import sys

import pytest
from agent_framework import MCPStreamableHTTPTool

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))

from clientprofiles import TenantSettingsValidationError, validate_client_profiles
from local_mcp import toolregistry
from local_mcp.toolregistry import (
    DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS,
    close_mcp_servers,
    connect_mcp_servers,
    resolve_mcp_servers,
)

SEED_PROFILES = os.path.abspath(os.path.join(
    os.path.dirname(__file__), '..', '..', '..', 'clientprofiles', 'seed', 'client_profiles.json'
))
LIVESTOCK = {"name": "livestock-water-consumption", "url": "http://remote-mcp-servers:8004/livestock/mcp"}
FISHING = {"name": "bc-fishing-licence-fee", "url": "http://remote-mcp-servers:8004/fishing-licence/mcp"}


def settings(**config):
    """client_settings as the FormSupportAgent receives them, with the given config keys."""
    return {"agentType": "formSupportAgent", "clientId": "tenant", "config": config}


@pytest.fixture(autouse=True)
def fresh_registry():
    """Each test starts with no shared clients."""
    toolregistry._clients.clear()
    yield
    toolregistry._clients.clear()


@pytest.mark.parametrize("client_settings", [None, {}, settings(), settings(mcpServers=[]), settings(mcpServers=None)])
def test_no_servers_returns_empty(client_settings):
    assert resolve_mcp_servers(client_settings) == []


def test_server_from_profile_is_streamable_http_client():
    [tool] = resolve_mcp_servers(settings(mcpServers=[LIVESTOCK]))
    assert isinstance(tool, MCPStreamableHTTPTool)
    assert tool.name == "livestock-water-consumption"
    assert tool.url == "http://remote-mcp-servers:8004/livestock/mcp"
    assert tool.allowed_tools is None
    assert not tool.is_connected


def test_default_timeout_and_profile_overrides():
    [default] = resolve_mcp_servers(settings(mcpServers=[LIVESTOCK]))
    [tuned] = resolve_mcp_servers(settings(mcpServers=[
        {**FISHING, "requestTimeoutSeconds": 5, "allowedTools": ["calculate_fishing_licence_fee"]},
    ]))
    assert default.request_timeout == DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS
    assert tuned.request_timeout == 5
    assert list(tuned.allowed_tools) == ["calculate_fishing_licence_fee"]


def test_multiple_servers_kept_in_profile_order():
    tools = resolve_mcp_servers(settings(mcpServers=[FISHING, LIVESTOCK]))
    assert [tool.url for tool in tools] == [FISHING["url"], LIVESTOCK["url"]]


def test_clients_are_shared_for_the_same_definition():
    first = resolve_mcp_servers(settings(mcpServers=[LIVESTOCK]))
    second = resolve_mcp_servers(settings(mcpServers=[FISHING, LIVESTOCK]))
    assert second[1] is first[0]


def test_changed_definition_gets_its_own_client():
    [first] = resolve_mcp_servers(settings(mcpServers=[LIVESTOCK]))
    [moved] = resolve_mcp_servers(settings(mcpServers=[{**LIVESTOCK, "url": "https://mcp.example.org/livestock/mcp"}]))
    assert moved is not first
    assert moved.url == "https://mcp.example.org/livestock/mcp"


@pytest.mark.parametrize("server, message", [
    ({"name": "livestock"}, "url"),
    ({"url": LIVESTOCK["url"]}, "name"),
    ({"name": " ", "url": LIVESTOCK["url"]}, "name is required"),
    ({"name": "livestock", "url": "/livestock/mcp"}, "absolute http"),
    ({"name": "livestock", "url": "ftp://host/livestock/mcp"}, "absolute http"),
    ({**LIVESTOCK, "requestTimeoutSeconds": 0}, "requestTimeoutSeconds"),
    ({**LIVESTOCK, "allowedTools": []}, "allowedTools must name at least one tool"),
])
def test_invalid_server_raises(server, message):
    with pytest.raises(ValueError, match=message):
        resolve_mcp_servers(settings(mcpServers=[server]))


def test_duplicate_server_names_raise():
    with pytest.raises(ValueError, match="duplicated: livestock-water-consumption"):
        resolve_mcp_servers(settings(mcpServers=[LIVESTOCK, {**LIVESTOCK, "url": FISHING["url"]}]))


def test_servers_not_a_list_raises():
    with pytest.raises(ValueError, match="must be a list"):
        resolve_mcp_servers(settings(mcpServers=LIVESTOCK))


@pytest.mark.parametrize("legacy", [["LIVESTOCK_WATER_CONSUMPTION_TOOLS"], []])
def test_retired_tool_set_names_are_rejected(legacy):
    with pytest.raises(ValueError, match="config.mcpServers"):
        resolve_mcp_servers(settings(mcpTools=legacy, mcpServers=[LIVESTOCK]))


def test_profile_validation_rejects_retired_tool_set_names():
    with open(SEED_PROFILES, encoding="utf-8") as handle:
        profile = json.load(handle)[0]
    form_support = next(s for s in profile["subAgents"] if s["agentType"] == "formSupportAgent")
    form_support["config"]["mcpTools"] = ["LIVESTOCK_WATER_CONSUMPTION_TOOLS"]
    with pytest.raises(TenantSettingsValidationError, match="config.mcpTools"):
        validate_client_profiles([profile])


def test_seed_profiles_are_valid_and_their_servers_resolve():
    with open(SEED_PROFILES, encoding="utf-8") as handle:
        profiles = json.load(handle)
    validate_client_profiles(profiles)
    for profile in profiles:
        for subagent in profile["subAgents"]:
            if subagent["agentType"] == "formSupportAgent":
                resolve_mcp_servers(subagent)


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
    asyncio.run(connect_mcp_servers([connected, disconnected]))
    asyncio.run(connect_mcp_servers([connected, disconnected]))
    assert (connected.connects, disconnected.connects) == (0, 1)


def test_close_closes_and_forgets_all_clients():
    tool = _FakeTool(True)
    toolregistry._clients[("livestock", LIVESTOCK["url"], 30, None)] = tool
    asyncio.run(close_mcp_servers())
    assert tool.closes == 1
    assert toolregistry._clients == {}
