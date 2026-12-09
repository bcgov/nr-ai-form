import json

import pytest
from mcp import Client

from livestock.server import mcp

pytestmark = pytest.mark.anyio

TOOL_NAMES = {
    "calculate_livestock_water_consumption_days",
    "calculate_livestock_water_consumption_weeks",
    "calculate_livestock_water_consumption_months",
    "calculate_livestock_water_consumption_years",
    "calculate_multiple_livestock_water_consumption",
    "list_supported_livestock_types",
}


async def call(name, arguments):
    async with Client(mcp) as client:
        return await client.call_tool(name, arguments)


async def test_lists_the_livestock_tool_set():
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == TOOL_NAMES
    assert all(tool.annotations.read_only_hint for tool in tools)


@pytest.mark.parametrize(
    ("tool", "period_argument", "period_days"),
    [
        ("calculate_livestock_water_consumption_days", "days", 1),
        ("calculate_livestock_water_consumption_weeks", "weeks", 7),
        ("calculate_livestock_water_consumption_months", "months", 30),
        ("calculate_livestock_water_consumption_years", "years", 365),
    ],
)
async def test_single_period_calculation(tool, period_argument, period_days):
    result = await call(tool, {"livestock_type": "beef", "livestock_count": 10, period_argument: 2})

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["total_period_days"] == 2 * period_days
    assert payload["total_water_consumption_m3"] == pytest.approx(
        payload["daily_water_consumption_m3_per_animal"] * 10 * 2 * period_days
    )
    assert result.structured_content == payload


async def test_multiple_entries_are_combined():
    entries = [
        {"livestock_type": "beef", "livestock_count": 10, "period_type": "years", "period_count": 1},
        {"livestock_type": "poultry_broiler", "livestock_count": 20, "period_type": "months", "period_count": 10},
    ]
    result = await call("calculate_multiple_livestock_water_consumption", {"livestock_entries_json": json.dumps(entries)})

    assert not result.is_error
    payload = json.loads(result.content[0].text)
    assert payload["entry_count"] == 2
    assert payload["combined_total_water_consumption_m3"] == pytest.approx(184.72)


async def test_supported_types_come_back_as_one_json_block():
    result = await call("list_supported_livestock_types", {})

    assert len(result.content) == 1
    assert "beef" in json.loads(result.content[0].text)["livestock_types"]


@pytest.mark.parametrize(
    ("tool", "arguments", "message"),
    [
        (
            "calculate_livestock_water_consumption_days",
            {"livestock_type": "unicorn", "livestock_count": 1, "days": 1},
            "Unsupported livestock_type 'unicorn'",
        ),
        (
            "calculate_livestock_water_consumption_days",
            {"livestock_type": "beef", "livestock_count": 0, "days": 1},
            "livestock_count must be greater than 0",
        ),
        (
            "calculate_multiple_livestock_water_consumption",
            {"livestock_entries_json": "not json"},
            "must be a JSON array string",
        ),
        (
            "calculate_multiple_livestock_water_consumption",
            {"livestock_entries_json": '{"livestock_type": "beef"}'},
            "must be a JSON array of livestock entry objects",
        ),
    ],
)
async def test_invalid_input_message_reaches_the_model(tool, arguments, message):
    result = await call(tool, arguments)

    assert result.is_error
    assert message in result.content[0].text
