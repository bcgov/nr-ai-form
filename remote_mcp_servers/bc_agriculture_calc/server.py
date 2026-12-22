"""BC Agriculture Calculator MCP server: irrigation water demand of a BC land parcel.

Serves the parcel water demand tools over Streamable HTTP (mounted at
``/bc-agriculture-calc/mcp`` by ``app.py``). Moved from the bcwatercalc project's
``mcp-server`` folder (bc-water-calc.src.2026-09-14), where it ran on its own on
port 8090. Looking a parcel up by street address was added here.

Unlike the other tool sets, this one is not a pure calculation: it reads the
bcwatercalc PostgreSQL/PostGIS database (``BCWATERCALC_DB_*``) and calls the
public ParcelMap BC WFS (openmaps.gov.bc.ca) and, for a street address, the BC
Address Geocoder (geocoder.api.gov.bc.ca, ``GEOCODER_API_KEY``). The tools are synchronous, so the
SDK runs them in a worker thread and a slow lookup does not hold up the other
servers in the process. ``/bc-agriculture-calc/health`` reports whether the
database answers; the app-wide ``/health`` stays a liveness probe, so the other
tool sets keep serving when this database is down.
"""

from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

from bc_agriculture_calc import calculator
from bc_agriculture_calc.calculator import CalculatorError
from bc_agriculture_calc.models import ParcelLookup, ParcelWaterDemand, TypeOptions

mcp = MCPServer(
    "bc-agriculture-calculator",
    title="BC Agriculture Calculator",
    instructions=(
        "Estimates the irrigation water demand of a land parcel in British Columbia, using the BC "
        "Agriculture Water Calculator's climate data (500 m grid) and method. Identify the parcel by its "
        "PID (e.g. 002-087-651), its street address (e.g. 1951 Qu'Appelle Blvd, Kamloops, BC) or a "
        "longitude/latitude point inside it. Use "
        "list_crop_irrigation_soil_types for valid crop, irrigation and soil values. Results are modelled "
        "irrigation demand, not metered water use."
    ),
    version="1.1.0",
)

# Reads the database, ParcelMap BC and the BC Address Geocoder (outside services); changes nothing.
_PARCEL_QUERY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)

Pid = Annotated[str | None, Field(description="ParcelMap BC parcel identifier, e.g. '002-087-651' or '002087651'. "
                                              "Give one of this, address, or longitude and latitude.")]
Address = Annotated[str | None, Field(max_length=300, description=(
    "Street address of the parcel, with street number and city, e.g. \"UNIT 104 - 1951 Qu'Appelle Blvd, Kamloops, "
    "BC\". Its PID is looked up with the BC Address Geocoder. Use it when the PID is not known."))]
Longitude = Annotated[float | None, Field(ge=-180, le=180, description="Longitude (WGS84) of a point inside the "
                                                                       "parcel, like clicking it in the app")]
Latitude = Annotated[float | None, Field(ge=-90, le=90, description="Latitude (WGS84) of a point inside the parcel")]


def _run(fn, *args, **kwargs):
    """Turns expected failures into a tool error the model can read and act on.

    CalculatorError covers bad input, a parcel that is not found and an
    unreachable database, ParcelMap BC or geocoder, each worded for the caller. Anything
    else is a bug and stays a generic error, its details kept on the server.
    """
    try:
        return fn(*args, **kwargs)
    except CalculatorError as e:
        raise ToolError(str(e)) from e


@mcp.tool(
    title="Calculate parcel irrigation water demand",
    annotations=_PARCEL_QUERY,
    description=(
        "Estimate how much irrigation water a BC land parcel needs, as the BC Agriculture Water Calculator "
        "does. Takes the parcel's PID, street address, or a longitude/latitude point inside it. "
        "Looks up the parcel outline in ParcelMap BC, finds its 500 m climate cell, applies crop, "
        "irrigation and soil conversion factors and the irrigation season, and returns: the parcel, the "
        "inputs actually used, totals for the chosen months (m3, litres, US gallons, acre-feet, applied "
        "depth, irrigation days, peak flow rate) and a month-by-month breakdown. Crop, irrigation and soil "
        "left out default to the climate cell's values. IWD = irrigation water demand; CMD = climatic "
        "moisture deficit. Results are modelled demand, not metered use."
    ),
)
def calculate_parcel_water_demand(
    pid: Pid = None,
    longitude: Longitude = None,
    latitude: Latitude = None,
    crop: Annotated[str | None, Field(description="Crop type id or name, e.g. 'Apple', 'Blueberry' "
                                                  "(case-insensitive). Default: the climate cell's crop.")] = None,
    irrigation: Annotated[str | None, Field(description="Irrigation type, e.g. 'Drip', 'Sprinkler'. "
                                                        "Default: the climate cell's type.")] = None,
    soil: Annotated[str | None, Field(description="Soil id or name, e.g. 'L' or 'Loam'. "
                                                  "Default: the climate cell's soil.")] = None,
    cover_crop: Annotated[bool, Field(description="Grape grown with a cover crop (only changes Grape with Drip "
                                                  "or Sprinkler)")] = False,
    months: Annotated[str | list[str | int] | None, Field(
        description="Months to irrigate and report, e.g. 'Jun-Sep', 'June, July, August' or [6, 7, 8]. The "
                    "season runs from the 1st of the first month to the last day of the last month. "
                    "Default: the climate cell's growing season, reported for the whole year.")] = None,
    season_start_day: Annotated[int | None, Field(ge=1, le=366, description="Irrigation season start as day of "
                                                                           "year; use instead of months")] = None,
    season_end_day: Annotated[int | None, Field(ge=1, le=366, description="Irrigation season end as day of "
                                                                         "year; use instead of months")] = None,
    year: Annotated[int | None, Field(ge=1900, le=2100, description="Year for month boundaries. "
                                                                    "Default: the current year, as the app does.")] = None,
    irrigated_area_m2: Annotated[float | None, Field(gt=0, description="Irrigated area in square metres. "
                                                                       "Default: the whole parcel.")] = None,
    method: Annotated[Literal["point", "weighted"], Field(
        description="point: one climate cell, as the app does. weighted: every cell the parcel overlaps, "
                    "each for its share of the area.")] = "point",
    address: Address = None,
) -> ParcelWaterDemand:
    return _run(calculator.calculate, pid=pid, lon=longitude, lat=latitude, address=address, crop=crop,
                irrigation=irrigation, soil=soil, cover_crop=cover_crop, months=months, season_start_day=season_start_day,
                season_end_day=season_end_day, year=year, irrigated_area_m2=irrigated_area_m2, method=method)


@mcp.tool(
    title="Look up a BC land parcel",
    annotations=_PARCEL_QUERY,
    description=(
        "Find a BC land parcel in ParcelMap BC by PID, street address, or a longitude/latitude point inside it, "
        "and return "
        "its PID, class, owner type, area and a point inside it; for an address, also the address it was "
        "matched to and every PID there. Optionally include the outline as GeoJSON."
    ),
)
def lookup_parcel(
    pid: Pid = None,
    longitude: Longitude = None,
    latitude: Latitude = None,
    include_geometry: Annotated[bool, Field(description="Include the parcel outline as GeoJSON "
                                                        "(can be large)")] = False,
    address: Address = None,
) -> ParcelLookup:
    return _run(calculator.lookup_parcel, pid=pid, lon=longitude, lat=latitude, address=address,
                include_geometry=include_geometry)


@mcp.tool(
    title="List crop, irrigation and soil types",
    # Reads only the bcwatercalc database, no outside service.
    annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    description=(
        "List the valid crop, irrigation and soil types for calculate_parcel_water_demand, with the "
        "conversion factor each applies to the climate cell's irrigation water demand."
    ),
)
def list_crop_irrigation_soil_types() -> TypeOptions:
    return _run(calculator.list_types)


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> JSONResponse:
    """Served at /bc-agriculture-calc/health: 200 only when the database and its water_demand schema answer."""
    try:
        await run_in_threadpool(calculator.ping)
    except CalculatorError as e:
        return JSONResponse({"status": "error", "database": str(e)}, status_code=503)
    return JSONResponse({"status": "ok", "database": "ok"})
