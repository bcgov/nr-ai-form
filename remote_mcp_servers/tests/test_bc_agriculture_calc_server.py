"""BC Agriculture Calculator tool set: tool surface, input checks and error reporting.

These run without the bcwatercalc database or ParcelMap BC: the input errors
tested are raised before either is reached, and the database is pointed at a
closed port. The endpoint tests (endpoint_tests/, CHECK_BC_AGRICULTURE_DB=1)
cover real calculations against a running database.
"""

import datetime
import socket

import pytest
from mcp import Client
from starlette.testclient import TestClient

from app import create_app
from bc_agriculture_calc import calculator
from bc_agriculture_calc.calculator import CalculatorError
from bc_agriculture_calc.server import mcp

TOOL_NAMES = {"calculate_parcel_water_demand", "lookup_parcel", "list_crop_irrigation_soil_types"}


async def call(name, arguments):
    async with Client(mcp) as client:
        return await client.call_tool(name, arguments)


@pytest.fixture
def database_down(monkeypatch):
    """Point the calculator at a local port nothing listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(calculator, "DB_HOST", "127.0.0.1")
    monkeypatch.setattr(calculator, "DB_PORT", port)


@pytest.mark.anyio
async def test_lists_the_parcel_tool_set():
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools

    assert {tool.name for tool in tools} == TOOL_NAMES
    assert all(tool.annotations.read_only_hint for tool in tools)
    calculate = next(tool for tool in tools if tool.name == "calculate_parcel_water_demand")
    assert calculate.input_schema["properties"]["method"]["enum"] == ["point", "weighted"]
    assert calculate.output_schema is not None  # structured result for the model


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"pid": "002-087-651", "months": "Smarch"}, "Unknown month 'Smarch'"),
        ({"pid": "002-087-651", "months": "Sep-Jun"}, "must run forwards within one calendar year"),
        (
            {"pid": "002-087-651", "months": "Jun", "season_start_day": 100, "season_end_day": 200},
            "Give months or season_start_day/season_end_day, not both",
        ),
        ({"pid": "002-087-651", "season_start_day": 100}, "Give both season_start_day and season_end_day"),
        (
            {"pid": "002-087-651", "season_start_day": 200, "season_end_day": 100, "year": 2025},
            "Season days must satisfy 1 <= start <= end <= 365 in 2025",
        ),
    ],
)
async def test_invalid_input_message_reaches_the_model(arguments, message):
    result = await call("calculate_parcel_water_demand", arguments)

    assert result.is_error
    assert message in result.content[0].text


@pytest.mark.anyio
async def test_unreachable_database_is_reported_to_the_model(database_down):
    result = await call("list_crop_irrigation_soil_types", {})

    assert result.is_error
    assert "Cannot connect to the bcwatercalc database at 127.0.0.1" in result.content[0].text


def test_health_reports_the_database_without_failing_the_app(database_down, monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("MCP_AUTH_TOKENS", raising=False)
    with TestClient(create_app(host="0.0.0.0")) as client:
        server_health = client.get("/bc-agriculture-calc/health")
        app_health = client.get("/health")

    assert server_health.status_code == 503
    assert server_health.json()["status"] == "error"
    assert "Cannot connect to the bcwatercalc database" in server_health.json()["database"]
    assert app_health.status_code == 200  # livestock and fishing licence keep serving


@pytest.mark.parametrize(
    ("months", "expected"),
    [
        ("Jun-Sep", [6, 7, 8, 9]),
        ("June, July, August", [6, 7, 8]),
        ([6, 7, 8], [6, 7, 8]),
        (["jun", "Aug."], [6, 8]),
        ("6,7 8", [6, 7, 8]),
    ],
)
def test_parse_months(months, expected):
    assert calculator.parse_months(months) == expected


def test_months_set_the_irrigation_season():
    report_months, start, end, period, text = calculator.irrigation_season("Feb-Mar", None, None, 2024)

    assert report_months == [2, 3]
    assert start == 32  # 1 February
    assert end == datetime.date(2024, 3, 31).timetuple().tm_yday  # leap year: day 91
    assert period == "February-March"
    assert text.startswith("01 Feb - 31 Mar 2024")


def test_months_with_a_gap_are_reported_as_such():
    _, _, _, period, text = calculator.irrigation_season("Jun, Aug", None, None, 2025)

    assert period == "June, August"
    assert "months in between are left out of the totals" in text


def test_no_season_means_the_climate_cell_default():
    assert calculator.irrigation_season(None, None, None, 2025) == (list(range(1, 13)), None, None, "Year", None)


@pytest.mark.parametrize(("pid", "expected"), [("002-087-651", "002087651"), ("2087651", "002087651")])
def test_normalize_pid(pid, expected):
    assert calculator.normalize_pid(pid) == expected


@pytest.mark.parametrize("pid", ["abc", "1234567890", "PID 12"])
def test_invalid_pid(pid):
    with pytest.raises(CalculatorError, match="Invalid PID"):
        calculator.normalize_pid(pid)


def test_resolve_type_matches_id_or_name_and_lists_valid_values():
    options = [
        calculator.TypeOption(id="L", name="Loam", conversion_factor=1.0),
        calculator.TypeOption(id="Drip", name="Drip", conversion_factor=0.9),
    ]

    assert calculator.resolve_type(options, "loam", "soil type") == "L"
    assert calculator.resolve_type(options, " l ", "soil type") == "L"
    assert calculator.resolve_type(options, None, "soil type") is None
    with pytest.raises(CalculatorError, match=r"Unknown soil type 'Clay'. Valid values: L \(Loam\), Drip"):
        calculator.resolve_type(options, "Clay", "soil type")
