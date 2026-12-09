"""BC recreational freshwater fishing licence fee MCP server.

Serves the ``FISHING_LICENCE_FEE_CALCULATION_TOOLS`` tool set over Streamable
HTTP (mounted at ``/fishing-licence/mcp`` by ``app.py``). Tool names, arguments
and descriptions match the in-process tools the FormSupportAgent used before,
so prompts that rely on them keep working.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from fishing_licence.calculator import (
    calculate_fishing_licence_fee,
    get_fee_schedule,
)
from tool_errors import invalid_input_as_tool_error

# Pure calculations over a static fee table: no side effects, same input -> same output.
_CALCULATION = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)

mcp = MCPServer(
    "bc-fishing-licence-fee",
    title="BC Fishing Licence Fees",
    instructions=(
        "Calculates BC recreational freshwater fishing licence fees and returns "
        "the published fee schedule."
    ),
    version="0.1.0",
)


@mcp.tool(
    name="calculate_fishing_licence_fee",
    description=(
        "Calculate the total cost of a BC recreational freshwater fishing licence. "
        "Returns an itemized fee breakdown including base licence, conservation "
        "surcharge stamps, White Sturgeon Conservation Licence (if selected), and "
        "Classified Waters Licence (if applicable). "
        "residency: 'resident', 'non-resident', or 'alien'. "
        "duration: 'one-day', 'eight-day', or 'annual'. "
        "surcharges: list of zero or more values from "
        "'steelhead', 'salmon', 'rainbow-char', 'sturgeon'. "
        "is_senior: true if applicant is 65+ (applies to resident annual only). "
        "has_disability_reduction: true if applicant holds a Certificate of Eligibility "
        "(resident annual only; takes precedence over senior rate). "
        "classified_waters: true to add a Classified Waters Licence. "
        "classified_waters_days: number of days for non-resident classified waters (default 1)."
    ),
    annotations=_CALCULATION,
)
def tool_calculate_fishing_licence_fee(
    residency: str,
    duration: str,
    is_senior: bool = False,
    has_disability_reduction: bool = False,
    surcharges: list[str] | None = None,
    classified_waters: bool = False,
    classified_waters_days: int = 1,
) -> dict[str, Any]:
    with invalid_input_as_tool_error():
        return calculate_fishing_licence_fee(
            residency=residency,
            duration=duration,
            is_senior=is_senior,
            has_disability_reduction=has_disability_reduction,
            surcharges=surcharges or [],
            classified_waters=classified_waters,
            classified_waters_days=classified_waters_days,
        )


@mcp.tool(
    name="get_fishing_licence_fee_schedule",
    description=(
        "Return the complete BC recreational freshwater fishing licence fee schedule, "
        "including base fees by residency and duration, conservation surcharge stamp "
        "fees, White Sturgeon Conservation Licence fees, and Classified Waters Licence "
        "fees. Useful when the user asks what fees exist or wants to compare rates."
    ),
    annotations=_CALCULATION,
)
def tool_get_fishing_licence_fee_schedule() -> dict[str, Any]:
    return get_fee_schedule()
