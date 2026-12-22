"""BC Agriculture Calculator tool set: tool surface, input checks and error reporting.

These run without the bcwatercalc database, ParcelMap BC or the geocoder (faked): the input errors
tested are raised before either is reached, and the database is pointed at a
closed port. The endpoint tests (endpoint_tests/, CHECK_BC_AGRICULTURE_DB=1)
cover real calculations against a running database.
"""

import datetime
import io
import json
import socket
import urllib.error
import urllib.parse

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


SITE_ID = "07cd106f-7c24-40bc-b9ac-455463a8f7c6"


def site(address="1951 Qu'Appelle Blvd, Kamloops, BC", score=100, precision="CIVIC_NUMBER", site_id=SITE_ID, faults=()):
    """A geocoder feature; faults are (element, fault, penalty)."""
    return {"properties": {"fullAddress": address, "score": score, "matchPrecision": precision, "siteID": site_id,
                           "faults": [dict(zip(("element", "fault", "penalty"), f)) for f in faults]}}


@pytest.fixture
def geocoder(monkeypatch):
    """Stands in for the geocoder's HTTP API: set .features and .pids, read .requests."""

    class Geocoder:
        features = [site()]
        pids = "030695104"
        status = 200
        requests = []

        def urlopen(self, request, timeout):
            self.requests.append(request)
            is_pids = "/parcels/pids/" in request.full_url
            if is_pids and self.status != 200:
                raise urllib.error.HTTPError(request.full_url, self.status, "Unauthorized", {}, None)
            body = {"siteID": SITE_ID, "pids": self.pids} if is_pids else {"features": self.features}
            return io.BytesIO(json.dumps(body).encode())

    fake = Geocoder()
    fake.requests = []
    monkeypatch.setenv("GEOCODER_API_KEY", "test-key")
    monkeypatch.delenv("GEOCODER_URL", raising=False)
    monkeypatch.setattr(calculator.urllib.request, "urlopen", fake.urlopen)
    return fake


def test_address_is_resolved_to_a_pid_in_two_steps(geocoder):
    address = "UNIT 104 \u2013 1951 Qu'Appelle Blvd, Kamloops, BC"
    match = calculator.find_address(address)

    assert match.pids == ["030695104"]
    assert match.matched_address == "1951 Qu'Appelle Blvd, Kamloops, BC"
    addresses, pids = geocoder.requests
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(addresses.full_url).query)
    assert query["addressString"] == [address]
    assert pids.full_url == f"https://geocoder.api.gov.bc.ca/parcels/pids/{SITE_ID}.json"
    assert pids.get_header("Apikey") == "test-key"  # a header, so the key is in no URL


@pytest.mark.parametrize(
    ("value", "base"),
    [("https://geocoder.example/", "https://geocoder.example"), ("", "https://geocoder.api.gov.bc.ca")],
)
def test_geocoder_url_comes_from_the_environment(geocoder, monkeypatch, value, base):
    monkeypatch.setenv("GEOCODER_URL", value)

    calculator.find_address("1951 Qu'Appelle Blvd, Kamloops, BC")

    assert [r.full_url.startswith(f"{base}/{path}") for r, path in
            zip(geocoder.requests, ("addresses.json?", "parcels/pids/"), strict=True)] == [True, True]


@pytest.mark.parametrize(
    ("value", "base"),
    [("https://parcelmap.example/ows", "https://parcelmap.example/ows"), ("", "https://openmaps.gov.bc.ca/geo/pub/ows")],
)
def test_parcelmap_url_comes_from_the_environment(geocoder, monkeypatch, value, base):
    monkeypatch.setenv("PARCELMAP_WFS_URL", value)

    calculator.fetch_parcels("PID='002087651'")

    assert geocoder.requests[0].full_url.startswith(f"{base}?service=WFS&")


def test_address_with_several_parcels_and_differences(geocoder):
    geocoder.pids = "030695104, 2087651"
    geocoder.features = [site(score=97, faults=[("UNIT_NUMBER", "notMatched", 1), ("PROVINCE", "missing", 1)])]

    match = calculator.find_address("UNIT 9999 1951 Qu'Appelle Blvd, Kamloops")

    assert match.pids == ["030695104", "002087651"]
    assert match.differences == ["UNIT_NUMBER notMatched"]


@pytest.mark.parametrize(
    ("features", "message"),
    [
        ([], "No match for address"),
        ([site(score=78, precision="STREET", site_id="")], "No exact match for address"),
        ([site(score=91, precision="BLOCK", site_id="")], "No exact match for address"),
        ([site(score=59, faults=[("LOCALITY", "notMatched", 35)])], "No exact match for address"),
        ([site(score=90, faults=[("LOCALITY", "missing", 10)])], "has no city or town"),
        ([site("1 A St, Hope, BC"), site("1 A Rd, Hope, BC", site_id="other")], "1 A St, Hope, BC; 1 A Rd, Hope, BC"),
    ],
)
def test_uncertain_address_is_turned_down(geocoder, features, message):
    geocoder.features = features

    with pytest.raises(CalculatorError, match=message):
        calculator.find_address("somewhere")
    assert len(geocoder.requests) == 1  # no PID is requested


@pytest.mark.parametrize("pids", ["", None])
def test_address_without_a_pid(geocoder, pids):
    geocoder.pids = pids

    with pytest.raises(CalculatorError, match="has no PID for"):
        calculator.find_address("1951 Qu'Appelle Blvd, Kamloops, BC")


def test_rejected_geocoder_key_is_reported_without_the_key(geocoder):
    geocoder.status = 401

    with pytest.raises(CalculatorError, match="rejected the server's GEOCODER_API_KEY") as error:
        calculator.find_address("1951 Qu'Appelle Blvd, Kamloops, BC")
    assert "test-key" not in str(error.value)


@pytest.mark.anyio
@pytest.mark.parametrize("tool", ["calculate_parcel_water_demand", "lookup_parcel"])
async def test_address_without_a_geocoder_key_is_reported_to_the_model(monkeypatch, tool):
    monkeypatch.setenv("GEOCODER_API_KEY", "")
    result = await call(tool, {"address": "1951 Qu'Appelle Blvd, Kamloops, BC"})

    assert result.is_error
    assert "GEOCODER_API_KEY is not set" in result.content[0].text


@pytest.mark.anyio
@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"address": " "},
        {"longitude": -120.3},
        {"pid": "002-087-651", "address": "1951 Qu'Appelle Blvd, Kamloops, BC"},
        {"longitude": -120.3, "latitude": 50.7, "address": "1951 Qu'Appelle Blvd, Kamloops, BC"},
    ],
)
async def test_parcel_is_identified_one_way(arguments):
    result = await call("lookup_parcel", arguments)

    assert result.is_error
    assert "Give one of pid, address, or both longitude and latitude" in result.content[0].text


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
