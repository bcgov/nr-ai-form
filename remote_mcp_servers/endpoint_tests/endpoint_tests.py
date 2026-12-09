"""Test the remote MCP endpoints over Streamable HTTP, the way a client uses them.

MCP_CLIENT picks the client under test:
  agent-framework  agent-framework-core MCPStreamableHTTPTool on mcp 1.x, as the
                   FormSupportAgent uses it (initialize handshake, 2025-11-25)
  mcp-latest       the MCP Python SDK 2.x Client

Checks compare results with the calculators' own arithmetic rather than fixed
totals, so updating calc.json or rates.json does not break them.
Prints one PASS/FAIL line per check and exits 1 if any check fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
import warnings

warnings.filterwarnings("ignore", message=r"\[.*\] .* is experimental")

BASE_URL = os.getenv("REMOTE_MCP_SERVERS_URL", "http://localhost:8004").rstrip("/")
MCP_CLIENT = os.getenv("MCP_CLIENT", "agent-framework")
CHECK_HOST_ALLOWLIST = os.getenv("CHECK_HOST_ALLOWLIST") == "1"

SERVERS = {
    "livestock-water-consumption": "/livestock/mcp",
    "bc-fishing-licence-fee": "/fishing-licence/mcp",
}
LIVESTOCK_TOOLS = {
    "calculate_livestock_water_consumption_days",
    "calculate_livestock_water_consumption_weeks",
    "calculate_livestock_water_consumption_months",
    "calculate_livestock_water_consumption_years",
    "calculate_multiple_livestock_water_consumption",
    "list_supported_livestock_types",
}
FISHING_LICENCE_TOOLS = {"calculate_fishing_licence_fee", "get_fishing_licence_fee_schedule"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "endpoint-tests", "version": "1.0"},
    },
}

failures = 0


async def check(name, test):
    global failures
    try:
        await test()
        print(f"PASS  {name}", flush=True)
    except Exception as exc:
        failures += 1
        print(f"FAIL  {name}  -> {type(exc).__name__}: {exc}", flush=True)


# --- Raw HTTP: the transport itself, independent of any MCP SDK -------------


def http(method, path, body=None, headers=None):
    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=json.dumps(body).encode() if body is not None else None,
        headers=headers or {},
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, response.headers, response.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read().decode()


MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


async def health():
    status, _, body = http("GET", "/health")
    assert status == 200, f"status {status}"
    assert json.loads(body)["servers"] == SERVERS, body


def stateless_json_initialize(path, server_name):
    async def test():
        status, headers, body = http("POST", path, INITIALIZE, MCP_HEADERS)
        assert status == 200, f"status {status}: {body[:200]}"
        assert headers["content-type"].startswith("application/json"), headers["content-type"]
        assert "mcp-session-id" not in headers, "server issued a session id; expected stateless"
        result = json.loads(body)["result"]
        assert result["serverInfo"]["name"] == server_name, result["serverInfo"]
        assert result["protocolVersion"] == "2025-11-25", result["protocolVersion"]

    return test


async def unknown_host_rejected():
    status, _, _ = http("POST", "/livestock/mcp", INITIALIZE, {**MCP_HEADERS, "Host": "evil.example:8004"})
    assert status == 421, f"status {status}; expected 421 Misdirected Request"


# --- MCP clients -------------------------------------------------------------


class AgentFrameworkClient:
    """MCPStreamableHTTPTool, configured as local_mcp/toolregistry.py configures it."""

    def __init__(self, name, url):
        from agent_framework import MCPStreamableHTTPTool

        self.tool = MCPStreamableHTTPTool(name=name, url=url, load_prompts=False, request_timeout=30)

    async def __aenter__(self):
        await self.tool.connect()
        return self

    async def __aexit__(self, *_):
        await self.tool.close()

    async def tool_names(self):
        return {function.name for function in self.tool.functions}

    async def call(self, name, arguments):
        """Return (is_error, text blocks)."""
        from agent_framework.exceptions import ToolExecutionException

        try:
            contents = await self.tool.call_tool(name, **arguments)
        except ToolExecutionException as exc:
            return True, [str(exc)]
        return False, [content.text for content in contents]


class LatestMcpClient:
    def __init__(self, _name, url):
        from mcp import Client

        self.client = Client(url)

    async def __aenter__(self):
        await self.client.__aenter__()
        return self

    async def __aexit__(self, *exc_info):
        await self.client.__aexit__(*exc_info)

    async def tool_names(self):
        return {tool.name for tool in (await self.client.list_tools()).tools}

    async def call(self, name, arguments):
        result = await self.client.call_tool(name, arguments)
        return result.is_error, [block.text for block in result.content]


CLIENTS = {"agent-framework": AgentFrameworkClient, "mcp-latest": LatestMcpClient}


async def ok_json(client, name, arguments):
    is_error, blocks = await client.call(name, arguments)
    assert not is_error, blocks
    assert len(blocks) == 1, f"{len(blocks)} content blocks; expected 1"
    return json.loads(blocks[0])


async def error_text(client, name, arguments):
    is_error, blocks = await client.call(name, arguments)
    assert is_error, f"expected a tool error, got {blocks}"
    return " ".join(blocks)


async def livestock_checks(client):
    async def tools_listed():
        assert await client.tool_names() == LIVESTOCK_TOOLS

    def single_period(period, days_per_period):
        async def test():
            payload = await ok_json(
                client,
                f"calculate_livestock_water_consumption_{period}",
                {"livestock_type": "beef", "livestock_count": 10, period: 2},
            )
            assert payload["total_period_days"] == 2 * days_per_period, payload
            expected = round(payload["daily_water_consumption_m3_per_animal"] * 10 * 2 * days_per_period, 6)
            assert payload["total_water_consumption_m3"] == expected, payload

        return test

    async def multiple_entries():
        entries = [
            {"livestock_type": "beef", "livestock_count": 10, "period_type": "years", "period_count": 1},
            {"livestock_type": "poultry_broiler", "livestock_count": 20, "period_type": "months", "period_count": 10},
        ]
        payload = await ok_json(
            client, "calculate_multiple_livestock_water_consumption", {"livestock_entries_json": json.dumps(entries)}
        )
        assert payload["entry_count"] == 2, payload
        parts = sum(item["total_water_consumption_m3"] for item in payload["calculations"])
        assert abs(payload["combined_total_water_consumption_m3"] - parts) < 1e-6, payload

    async def supported_types():
        payload = await ok_json(client, "list_supported_livestock_types", {})
        assert "beef" in payload["livestock_types"], payload

    async def unsupported_type_message():
        text = await error_text(
            client,
            "calculate_livestock_water_consumption_days",
            {"livestock_type": "unicorn", "livestock_count": 1, "days": 1},
        )
        assert "Unsupported livestock_type 'unicorn'" in text, text

    async def malformed_json_message():
        text = await error_text(
            client, "calculate_multiple_livestock_water_consumption", {"livestock_entries_json": "not json"}
        )
        assert "must be a JSON array string" in text, text

    async def concurrent_calls():
        payloads = await asyncio.gather(
            *[
                ok_json(
                    client,
                    "calculate_livestock_water_consumption_days",
                    {"livestock_type": "sheep", "livestock_count": count, "days": 1},
                )
                for count in range(1, 21)
            ]
        )
        assert [p["livestock_count"] for p in payloads] == list(range(1, 21))

    await check("livestock: tools listed", tools_listed)
    for period, days in (("days", 1), ("weeks", 7), ("months", 30), ("years", 365)):
        await check(f"livestock: {period} calculation", single_period(period, days))
    await check("livestock: multiple entries combined", multiple_entries)
    await check("livestock: supported types in one block", supported_types)
    await check("livestock: unsupported type message reaches client", unsupported_type_message)
    await check("livestock: malformed JSON message reaches client", malformed_json_message)
    await check("livestock: 20 concurrent calls", concurrent_calls)


async def fishing_licence_checks(client):
    async def tools_listed():
        assert await client.tool_names() == FISHING_LICENCE_TOOLS

    async def fee_breakdown_adds_up():
        payload = await ok_json(
            client,
            "calculate_fishing_licence_fee",
            {
                "residency": "non-resident",
                "duration": "eight-day",
                "surcharges": ["salmon", "sturgeon"],
                "classified_waters": True,
                "classified_waters_days": 3,
            },
        )
        parts = payload["base_fee"] + sum(s["amount"] for s in payload["surcharge_fees"]) + payload["classified_waters_fee"]
        assert len(payload["surcharge_fees"]) == 2, payload
        assert abs(payload["total"] - round(parts, 2)) < 1e-6, payload

    async def fee_schedule():
        payload = await ok_json(client, "get_fishing_licence_fee_schedule", {})
        assert {"base_fees", "surcharges", "classified_waters"} <= payload.keys(), payload.keys()

    async def invalid_residency_message():
        text = await error_text(client, "calculate_fishing_licence_fee", {"residency": "martian", "duration": "annual"})
        assert "Invalid residency 'martian'" in text, text

    await check("fishing licence: tools listed", tools_listed)
    await check("fishing licence: fee breakdown adds up", fee_breakdown_adds_up)
    await check("fishing licence: fee schedule", fee_schedule)
    await check("fishing licence: invalid residency message reaches client", invalid_residency_message)


async def with_client(server_name, checks):
    client_class = CLIENTS[MCP_CLIENT]
    url = f"{BASE_URL}{SERVERS[server_name]}"
    try:
        async with client_class(server_name, url) as client:
            await checks(client)
    except Exception as exc:
        global failures
        failures += 1
        print(f"FAIL  {server_name}: could not connect to {url}  -> {type(exc).__name__}: {exc}", flush=True)


async def main():
    if MCP_CLIENT not in CLIENTS:
        sys.exit(f"MCP_CLIENT must be one of: {', '.join(CLIENTS)}")
    print(f"Testing {BASE_URL} with the {MCP_CLIENT} client", flush=True)

    await check("http: /health", health)
    for server_name, path in SERVERS.items():
        await check(f"http: {path} answers initialize statelessly with JSON", stateless_json_initialize(path, server_name))
    if CHECK_HOST_ALLOWLIST:
        await check("http: unknown Host header rejected", unknown_host_rejected)

    await with_client("livestock-water-consumption", livestock_checks)
    await with_client("bc-fishing-licence-fee", fishing_licence_checks)

    print(f"\n{'FAILED' if failures else 'OK'}: {failures} failure(s)", flush=True)
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
