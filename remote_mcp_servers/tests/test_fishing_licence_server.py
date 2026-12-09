import json

import pytest
from mcp import Client

from fishing_licence.server import mcp

pytestmark = pytest.mark.anyio


async def call(name, arguments):
    async with Client(mcp) as client:
        return await client.call_tool(name, arguments)


async def test_lists_the_fishing_licence_tool_set():
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    assert {tool.name for tool in tools} == {"calculate_fishing_licence_fee", "get_fishing_licence_fee_schedule"}


async def test_fee_calculation():
    result = await call(
        "calculate_fishing_licence_fee",
        {
            "residency": "non-resident",
            "duration": "eight-day",
            "surcharges": ["salmon", "sturgeon"],
            "classified_waters": True,
            "classified_waters_days": 3,
        },
    )

    assert not result.is_error
    assert json.loads(result.content[0].text)["total"] == pytest.approx(246.89)


async def test_optional_arguments_default():
    result = await call("calculate_fishing_licence_fee", {"residency": "resident", "duration": "annual"})

    payload = json.loads(result.content[0].text)
    assert payload["surcharge_fees"] == []
    assert payload["classified_waters_fee"] == 0


async def test_fee_schedule():
    result = await call("get_fishing_licence_fee_schedule", {})

    assert not result.is_error
    assert "base_fees" in json.loads(result.content[0].text)


async def test_invalid_input_message_reaches_the_model():
    result = await call("calculate_fishing_licence_fee", {"residency": "martian", "duration": "annual"})

    assert result.is_error
    assert "Invalid residency 'martian'" in result.content[0].text
