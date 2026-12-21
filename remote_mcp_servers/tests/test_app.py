"""The HTTP app: health probe, Streamable HTTP endpoints and the Host allowlist."""

import pytest
from starlette.testclient import TestClient

from app import create_app

# A handshake-era client (protocol 2025-11-25), like the mcp 1.x client inside
# agent-framework that the FormSupportAgent uses.
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test-client", "version": "1.0"},
    },
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    with TestClient(create_app(host="0.0.0.0")) as test_client:
        yield test_client


def test_health(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "servers": {
            "livestock-water-consumption": "/livestock/mcp",
            "bc-fishing-licence-fee": "/fishing-licence/mcp",
            "bc-agriculture-calculator": "/bc-agriculture-calc/mcp",
        },
    }


@pytest.mark.parametrize(
    ("path", "server_name"),
    [
        ("/livestock/mcp", "livestock-water-consumption"),
        ("/fishing-licence/mcp", "bc-fishing-licence-fee"),
        ("/bc-agriculture-calc/mcp", "bc-agriculture-calculator"),
    ],
)
def test_streamable_http_initialize_is_stateless_json(client, path, server_name):
    response = client.post(path, json=INITIALIZE, headers=MCP_HEADERS)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "mcp-session-id" not in response.headers  # stateless: any replica can serve the next request
    result = response.json()["result"]
    assert result["protocolVersion"] == "2025-11-25"
    assert result["serverInfo"]["name"] == server_name


def test_tools_list_over_http(client):
    response = client.post(
        "/livestock/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        headers={**MCP_HEADERS, "mcp-protocol-version": "2025-11-25"},
    )

    assert response.status_code == 200
    names = {tool["name"] for tool in response.json()["result"]["tools"]}
    assert "calculate_multiple_livestock_water_consumption" in names


def test_host_allowlist(monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "remote-mcp-servers:8004")
    with TestClient(create_app(host="0.0.0.0")) as client:
        allowed = client.post(
            "/livestock/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Host": "remote-mcp-servers:8004"}
        )
        rejected = client.post("/livestock/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Host": "evil.example:8004"})

    assert allowed.status_code == 200
    assert rejected.status_code in (400, 403, 421)
