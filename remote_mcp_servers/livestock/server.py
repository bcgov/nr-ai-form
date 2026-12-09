"""Livestock water-consumption MCP server.

Serves the ``LIVESTOCK_WATER_CONSUMPTION_TOOLS`` tool set over Streamable HTTP
(mounted at ``/livestock/mcp`` by ``app.py``). Tool names, arguments and
descriptions match the in-process tools the FormSupportAgent used before, so
prompts that rely on them keep working.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from livestock.calculator import (
    calculate_multiple_water_consumption,
    calculate_water_consumption,
    get_supported_livestock,
)
from tool_errors import invalid_input_as_tool_error

# Pure calculations over a static rate table: no side effects, same input -> same output.
_CALCULATION = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

mcp = MCPServer(
    "livestock-water-consumption",
    title="Livestock Water Consumption",
    instructions=(
        "Calculates livestock water consumption in cubic meters (m3) and the "
        "application fee for BC water licence applications."
    ),
    version="0.1.0",
)


@mcp.tool(
    name="calculate_livestock_water_consumption_days",
    description=(
        "Calculate livestock water consumption in cubic meters (m3) for a number "
        "of days."
    ),
    annotations=_CALCULATION,
)
def calculate_livestock_water_consumption_days(
    livestock_type: str,
    livestock_count: int | float,
    days: int | float,
) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        return calculate_water_consumption(livestock_type, livestock_count, "days", days)


@mcp.tool(
    name="calculate_livestock_water_consumption_weeks",
    description=(
        "Calculate livestock water consumption in cubic meters (m3) for a number "
        "of weeks."
    ),
    annotations=_CALCULATION,
)
def calculate_livestock_water_consumption_weeks(
    livestock_type: str,
    livestock_count: int | float,
    weeks: int | float,
) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        return calculate_water_consumption(livestock_type, livestock_count, "weeks", weeks)


@mcp.tool(
    name="calculate_livestock_water_consumption_months",
    description=(
        "Calculate livestock water consumption in cubic meters (m3) for a number "
        "of months. Assumes 30 days per month."
    ),
    annotations=_CALCULATION,
)
def calculate_livestock_water_consumption_months(
    livestock_type: str,
    livestock_count: int | float,
    months: int | float,
) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        return calculate_water_consumption(livestock_type, livestock_count, "months", months)


@mcp.tool(
    name="calculate_livestock_water_consumption_years",
    description=(
        "Calculate livestock water consumption in cubic meters (m3) for a number "
        "of years. Assumes 365 days per year."
    ),
    annotations=_CALCULATION,
)
def calculate_livestock_water_consumption_years(
    livestock_type: str,
    livestock_count: int | float,
    years: int | float,
) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        return calculate_water_consumption(livestock_type, livestock_count, "years", years)


@mcp.tool(
    name="calculate_multiple_livestock_water_consumption",
    description=(
        "Calculate combined livestock water consumption in cubic meters (m3) for "
        "multiple livestock entries. Input must be a JSON array string where each "
        "item contains livestock_type, livestock_count, period_type, and "
        "period_count. Example: "
        '[{"livestock_type":"beef","livestock_count":10,"period_type":"years","period_count":1},'
        '{"livestock_type":"poultry_broiler","livestock_count":20,"period_type":"months","period_count":10}]'
    ),
    annotations=_CALCULATION,
)
def calculate_multiple_livestock_water_consumption(livestock_entries_json: str) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        try:
            livestock_entries = json.loads(livestock_entries_json)
        except json.JSONDecodeError as exc:
            raise ValueError(f"livestock_entries_json must be a JSON array string: {exc}") from exc
        if not isinstance(livestock_entries, list) or not all(isinstance(e, dict) for e in livestock_entries):
            raise ValueError("livestock_entries_json must be a JSON array of livestock entry objects.")
        return calculate_multiple_water_consumption(livestock_entries)


@mcp.tool(
    name="list_supported_livestock_types",
    description="List supported livestock types for water-consumption calculations.",
    annotations=_CALCULATION,
)
def list_supported_livestock_types() -> dict[str, list[str]]:
    # One JSON object, not a bare list: MCP turns each list item into its own content block.
    return {"livestock_types": get_supported_livestock()}
