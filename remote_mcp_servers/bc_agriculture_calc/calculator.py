"""Irrigation water demand for a BC land parcel.

The same calculation as the bcwatercalc project's db/scripts/parcel_water_demand.py,
without the command line: look up the parcel in ParcelMap BC (the public layer the BC
Water Calculator uses when you click a property), then run the water_demand SQL
functions (bcwatercalc's db/init/03-water-demand.sql) on it. The script reaches the
database with `docker exec psql`; this module connects to it directly (the
BCWATERCALC_DB_* settings) and passes every value as a query parameter.
"""
import calendar
import datetime
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row

from bc_agriculture_calc.models import (AddressMatch, Inputs, MonthDemand, Parcel, ParcelLookup,
                                        ParcelWaterDemand, TypeOption, TypeOptions, WaterDemand)

# PARCELMAP_WFS_URL, GEOCODER_URL and GEOCODER_API_KEY are read when they are used, because
# app.py loads .env after importing this module.
WFS_DEFAULT_URL = "https://openmaps.gov.bc.ca/geo/pub/ows"
WFS_TIMEOUT_S = float(os.environ.get("PARCELMAP_TIMEOUT_S", "60"))
# BC Address Geocoder: street address -> site ID -> PIDs. Only the PID request needs the
# API key.
GEOCODER_DEFAULT_URL = "https://geocoder.api.gov.bc.ca"
GEOCODER_TIMEOUT_S = float(os.environ.get("GEOCODER_TIMEOUT_S", "15"))
# The geocoder always answers with its best guess, so weaker matches are turned down here.
# Precisions that identify one property, unlike BLOCK, STREET or LOCALITY:
GEOCODER_PRECISIONS = {"UNIT", "SITE", "OCCUPANT", "CIVIC_NUMBER"}
GEOCODER_MIN_SCORE = 80  # a misspelled street scores about 89, the right street in the wrong city 59
PARCEL_LAYER = "pub:WHSE_CADASTRE.PMBC_PARCEL_FABRIC_POLY_SVW"
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

# Prefixed because one process serves every tool set in remote_mcp_servers.
DB_HOST = os.environ.get("BCWATERCALC_DB_HOST", "localhost")
DB_PORT = int(os.environ.get("BCWATERCALC_DB_PORT", "5432"))
DB_NAME = os.environ.get("BCWATERCALC_DB_NAME", "bcwatercalc")
DB_USER = os.environ.get("BCWATERCALC_DB_USER", "awlc")
DB_PASSWORD = os.environ.get("BCWATERCALC_DB_PASSWORD", "awlc")
DB_STATEMENT_TIMEOUT_MS = int(os.environ.get("BCWATERCALC_DB_STATEMENT_TIMEOUT_MS", "120000"))


class CalculatorError(Exception):
    """A problem with the inputs, the parcel lookup or the database, worded for the caller."""


# ---- database ---------------------------------------------------------------

@contextmanager
def connect():
    try:
        conn = psycopg.connect(host=DB_HOST, port=DB_PORT, dbname=DB_NAME, user=DB_USER, password=DB_PASSWORD,
                               connect_timeout=10, autocommit=True, row_factory=dict_row,
                               options=f"-c statement_timeout={DB_STATEMENT_TIMEOUT_MS}")
    except psycopg.OperationalError as e:
        raise CalculatorError(f"Cannot connect to the bcwatercalc database at {DB_HOST}:{DB_PORT}; "
                              f"is the bcwatercalc-db container running? ({str(e).strip()})") from e
    try:
        yield conn
    except (psycopg.errors.UndefinedTable, psycopg.errors.UndefinedFunction,
            psycopg.errors.InvalidSchemaName) as e:
        raise CalculatorError(f"{e.diag.message_primary}. The water_demand schema is missing: load "
                              "bcwatercalc's db/init/03-water-demand.sql into the database.") from e
    except psycopg.Error as e:
        raise CalculatorError(f"Database error: {str(e).strip()}") from e
    finally:
        conn.close()


def ping():
    """Raises CalculatorError unless the database and the water_demand schema are reachable."""
    with connect() as conn:
        conn.execute("SELECT 1 FROM water_demand.crop_types LIMIT 1")


# ---- crop, irrigation and soil types ----------------------------------------

TYPE_VIEWS = {"crops": "crop_types", "irrigation_types": "irrigation_types", "soil_types": "soil_types"}
_types: TypeOptions | None = None
_types_lock = threading.Lock()


def type_options(conn) -> TypeOptions:
    """The valid ids, read once: they only change when the database is restored."""
    global _types
    with _types_lock:
        if _types is None:
            _types = TypeOptions(**{
                key: [TypeOption(**row) for row in conn.execute(
                    # The factors are stored as real; 3 decimals drops the float noise (0.800000011920929).
                    f"SELECT id, name, round(conversion_factor::numeric, 3)::float8 AS conversion_factor "
                    f"FROM water_demand.{view} ORDER BY name")]
                for key, view in TYPE_VIEWS.items()})
        return _types


def list_types() -> TypeOptions:
    with connect() as conn:
        return type_options(conn)


def resolve_type(options: list[TypeOption], value: str | None, label: str) -> str | None:
    """Case-insensitive match on id or display name; returns the id."""
    if value is None or not value.strip():
        return None
    wanted = value.strip().lower()
    for option in options:
        if wanted in (option.id.lower(), option.name.lower()):
            return option.id
    valid = ", ".join(o.id if o.id == o.name else f"{o.id} ({o.name})" for o in options)
    raise CalculatorError(f"Unknown {label} '{value}'. Valid values: {valid}")


# ---- irrigation season -------------------------------------------------------

def month_number(token: str) -> int:
    t = token.strip().lower().rstrip(".")
    if t.isdigit() and 1 <= int(t) <= 12:
        return int(t)
    if len(t) >= 3:
        for i, name in enumerate(MONTHS, 1):
            if name.lower().startswith(t):
                return i
    raise CalculatorError(f"Unknown month '{token}'. Use names (June), short names (Jun) or numbers (6).")


def parse_months(values: str | list[str | int]) -> list[int]:
    """'Jun-Sep' / ['June', 'July'] / '6,7,8' / [6, 7, 8] -> sorted month numbers."""
    if isinstance(values, str):
        values = [values]
    months = set()
    for token in (t for v in values for t in re.split(r"[,\s]+", str(v)) if t):
        if "-" in token:
            first, last = (month_number(x) for x in token.split("-", 1))
            if first > last:
                raise CalculatorError(f"Month range '{token}' must run forwards within one calendar year")
            months.update(range(first, last + 1))
        else:
            months.add(month_number(token))
    if not months:
        raise CalculatorError("months is empty")
    return sorted(months)


def day_to_date(year: int, day_of_year: int) -> datetime.date:
    return datetime.date(year, 1, 1) + datetime.timedelta(days=day_of_year - 1)


def irrigation_season(months, season_start_day, season_end_day, year):
    """-> (months to report, season start day, season end day, period label, season text or None).

    None for the days and text means the climate cell's default growing season.
    """
    if months and (season_start_day is not None or season_end_day is not None):
        raise CalculatorError("Give months or season_start_day/season_end_day, not both")
    if months:
        nums = parse_months(months)
        first = datetime.date(year, nums[0], 1)
        last = datetime.date(year, nums[-1], calendar.monthrange(year, nums[-1])[1])
        contiguous = nums == list(range(nums[0], nums[-1] + 1))
        period = (f"{MONTHS[nums[0] - 1]}-{MONTHS[nums[-1] - 1]}" if contiguous and len(nums) > 1
                  else ", ".join(MONTHS[m - 1] for m in nums))
        text = f"{first:%d %b} - {last:%d %b %Y} (from months)"
        if not contiguous:
            text += "; months in between are left out of the totals"
        return nums, first.timetuple().tm_yday, last.timetuple().tm_yday, period, text
    if season_start_day is not None or season_end_day is not None:
        if season_start_day is None or season_end_day is None:
            raise CalculatorError("Give both season_start_day and season_end_day")
        days_in_year = 366 if calendar.isleap(year) else 365
        if not 1 <= season_start_day <= season_end_day <= days_in_year:
            raise CalculatorError(f"Season days must satisfy 1 <= start <= end <= {days_in_year} in {year}")
        text = (f"{day_to_date(year, season_start_day):%d %b} - "
                f"{day_to_date(year, season_end_day):%d %b %Y} (from season days)")
        return list(range(1, 13)), season_start_day, season_end_day, "Year", text
    return list(range(1, 13)), None, None, "Year", None


# ---- address lookup ---------------------------------------------------------

def geocoder_url() -> str:
    return (os.environ.get("GEOCODER_URL", "").strip() or GEOCODER_DEFAULT_URL).rstrip("/")


def geocoder_api_key() -> str:
    key = os.environ.get("GEOCODER_API_KEY", "").strip()
    if not key:
        raise CalculatorError("Address lookup is not available: GEOCODER_API_KEY is not set on the server. "
                              "Give the parcel's PID, or a longitude and latitude inside it, instead.")
    return key


def geocoder_get(path: str, params: dict | None = None, api_key: str | None = None) -> dict:
    url = f"{geocoder_url()}/{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
    headers = {"User-Agent": "bc-agriculture-calculator-mcp"}
    if api_key:
        headers["apikey"] = api_key  # in a header, not the URL, to keep it out of logs
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=GEOCODER_TIMEOUT_S) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise CalculatorError("The BC Address Geocoder rejected the server's GEOCODER_API_KEY "
                                  f"(HTTP {e.code}). Give the parcel's PID instead.") from e
        raise CalculatorError(f"BC Address Geocoder request failed: {e}") from e
    except Exception as e:  # network errors, non-JSON error pages
        raise CalculatorError(f"BC Address Geocoder request failed: {e}") from e


def geocode_site(address: str) -> dict:
    """The properties of the geocoder's best match, if it is one certain property."""
    features = geocoder_get("addresses.json", {"addressString": address, "maxResults": 5}).get("features") or []
    matches = [f["properties"] for f in features]
    if not matches:
        raise CalculatorError(f"No match for address '{address}' in the BC Address Geocoder")
    best = matches[0]
    faults = {(f["element"], f["fault"]) for f in best["faults"]}
    if ("LOCALITY", "missing") in faults:
        raise CalculatorError(f"Address '{address}' has no city or town, so it could be in several places. "
                              "Add it, e.g. '1951 Qu'Appelle Blvd, Kamloops, BC'.")
    if (best["matchPrecision"] not in GEOCODER_PRECISIONS or not best["siteID"]
            or best["score"] < GEOCODER_MIN_SCORE or ("LOCALITY", "notMatched") in faults):
        raise CalculatorError(f"No exact match for address '{address}'; the closest is '{best['fullAddress']}' "
                              f"({best['matchPrecision']}, score {best['score']}). Check the street number, street "
                              "and city, or give the parcel's PID.")
    tied = {m["siteID"]: m["fullAddress"] for m in matches if m["score"] == best["score"] and m["siteID"]}
    if len(tied) > 1:
        raise CalculatorError(f"Address '{address}' matches several properties equally well: "
                              f"{'; '.join(tied.values())}. Give a more specific address, or the parcel's PID.")
    return best


def find_address(address: str) -> AddressMatch:
    """Street address -> site ID -> PIDs. Site IDs change over time, so they are not kept."""
    api_key = geocoder_api_key()
    site = geocode_site(address)
    result = geocoder_get(f"parcels/pids/{urllib.parse.quote(site['siteID'], safe='')}.json", api_key=api_key)
    # Comma-separated when the site has several parcels.
    pids = [normalize_pid(p) for p in (result.get("pids") or "").split(",") if p.strip()]
    if not pids:
        raise CalculatorError(f"The BC Address Geocoder has no PID for '{site['fullAddress']}'. Give the parcel's "
                              "PID, or a longitude and latitude inside it, instead.")
    return AddressMatch(
        matched_address=site["fullAddress"], score=site["score"], match_precision=site["matchPrecision"],
        # A left out province or an added postal code says nothing about the match.
        differences=[f"{f['element']} {f['fault']}" for f in site["faults"]
                     if f["penalty"] and f["element"] not in ("PROVINCE", "POSTAL_ADDRESS_ELEMENT")],
        pids=pids)


def resolve_address(pid, lon, lat, address) -> tuple[str | None, AddressMatch | None]:
    """Checks that the parcel is identified one way -> (PID to use, address match or None)."""
    address = (address or "").strip()
    if [pid is not None, lon is not None and lat is not None, bool(address)].count(True) != 1:
        raise CalculatorError("Give one of pid, address, or both longitude and latitude")
    if not address:
        return pid, None
    match = find_address(address)
    return match.pids[0], match


# ---- parcel lookup ----------------------------------------------------------

def wfs_url() -> str:
    return os.environ.get("PARCELMAP_WFS_URL", "").strip() or WFS_DEFAULT_URL


def fetch_parcels(cql_filter: str) -> list[dict]:
    params = {
        "service": "WFS", "version": "2.0.0", "request": "GetFeature",
        "typeNames": PARCEL_LAYER, "outputFormat": "application/json", "srsName": "EPSG:4326",
        "propertyName": "PID,PIN,PARCEL_CLASS,OWNER_TYPE,FEATURE_AREA_SQM,SHAPE",
        "cql_filter": cql_filter,
    }
    request = urllib.request.Request(wfs_url() + "?" + urllib.parse.urlencode(params),
                                     headers={"User-Agent": "bc-agriculture-calculator-mcp"})
    try:
        with urllib.request.urlopen(request, timeout=WFS_TIMEOUT_S) as resp:
            return json.load(resp)["features"]
    except Exception as e:  # network errors, non-JSON error pages
        raise CalculatorError(f"ParcelMap BC request failed: {e}") from e


def normalize_pid(pid: str) -> str:
    digits = re.sub(r"[\s-]", "", pid)
    if not digits.isdigit() or len(digits) > 9:
        raise CalculatorError(f"Invalid PID '{pid}': expected up to 9 digits, e.g. 002-087-651")
    return digits.zfill(9)


def find_parcel(conn, pid, lon, lat) -> tuple[dict, list[str]]:
    """-> (first matching ParcelMap BC feature, PIDs of any other matches)."""
    if pid is not None:
        pid = normalize_pid(pid)
        features = fetch_parcels(f"PID='{pid}'")
        if not features:
            raise CalculatorError(f"No parcel with PID {pid} in ParcelMap BC")
    else:
        # The layer's filter coordinates are BC Albers (EPSG:3005), not lon/lat.
        xy = conn.execute("SELECT ST_X(p) AS x, ST_Y(p) AS y FROM (SELECT ST_Transform(ST_SetSRID("
                          "ST_MakePoint(%s::float8, %s::float8), 4326), 3005) AS p) s", (lon, lat)).fetchone()
        features = fetch_parcels(f"INTERSECTS(SHAPE, POINT({xy['x']!r} {xy['y']!r}))")
        if not features:
            raise CalculatorError(f"No parcel at {lon}, {lat} (roads and water are not parcels)")
    others = [str(f["properties"].get("PID")) for f in features[1:]]
    return features[0], others


def _str_or_none(value):
    return None if value is None else str(value)


def describe_parcel(conn, feature: dict) -> Parcel:
    props = feature["properties"]
    row = conn.execute("""
        SELECT round(ST_Area(g::geography)::numeric, 1)::float8 AS polygon_area_m2,
               ST_GeometryType(g) AS geometry_type,
               ST_NPoints(g) AS vertices,
               round(ST_X(ST_PointOnSurface(g))::numeric, 6)::float8 AS lon,
               round(ST_Y(ST_PointOnSurface(g))::numeric, 6)::float8 AS lat
        FROM (SELECT ST_GeomFromGeoJSON(%s::text) AS g) s""", (json.dumps(feature["geometry"]),)).fetchone()
    area = props.get("FEATURE_AREA_SQM")
    return Parcel(pid=_str_or_none(props.get("PID")), pin=_str_or_none(props.get("PIN")),
                  parcel_class=props.get("PARCEL_CLASS"), owner_type=props.get("OWNER_TYPE"),
                  feature_area_m2=None if area is None else round(float(area), 1),
                  polygon_area_m2=row["polygon_area_m2"], geometry_type=row["geometry_type"],
                  vertices=row["vertices"], point_inside_lon_lat=[row["lon"], row["lat"]])


def lookup_parcel(pid=None, lon=None, lat=None, address=None, include_geometry=False) -> ParcelLookup:
    pid, address_match = resolve_address(pid, lon, lat, address)
    with connect() as conn:
        feature, others = find_parcel(conn, pid, lon, lat)
        if address_match:
            others += address_match.pids[1:]
        return ParcelLookup(parcel=describe_parcel(conn, feature), address_match=address_match,
                            other_matching_pids=others,
                            geometry=feature["geometry"] if include_geometry else None)


# ---- water demand -----------------------------------------------------------

# Arguments for water_demand.area_irrigation_demand_summary / area_monthly_irrigation_demand.
FN_ARGS = """ST_GeomFromGeoJSON(%(geom)s::text),
    p_crop_id => %(crop)s::text, p_irrig_id => %(irrig)s::text, p_soil_id => %(soil)s::text,
    p_has_cover_crop => %(cover_crop)s::boolean,
    p_season_start_day => %(season_start)s::integer, p_season_end_day => %(season_end)s::integer,
    p_irrigated_area_m2 => %(area_m2)s::float8, p_method => %(method)s::text,
    p_sample_point => ST_SetSRID(ST_MakePoint(%(lon)s::float8, %(lat)s::float8), 4326),
    p_year => %(year)s::integer"""

INPUTS_SQL = f"""
SELECT s.method, s.climate_cells, s.climateids, s.crop_ids, s.irrig_ids, s.soil_ids, s.soil_is_default,
       round(s.irrigated_area_m2::numeric, 1)::float8          AS irrigated_area_m2,
       round((s.irrigated_area_m2 / 10000)::numeric, 3)::float8 AS irrigated_area_ha,
       (SELECT min(w.growing_season_start_day)::integer FROM public.awdm_water_license_values w
         WHERE w.climateid = ANY(s.climateids))               AS default_season_start_day,
       (SELECT max(w.growing_season_end_day)::integer FROM public.awdm_water_license_values w
         WHERE w.climateid = ANY(s.climateids))               AS default_season_end_day
FROM water_demand.area_irrigation_demand_summary({FN_ARGS}) s"""

TOTALS_SQL = f"""
WITH m AS (
    SELECT * FROM water_demand.area_monthly_irrigation_demand({FN_ARGS})
    WHERE month_num = ANY(%(months)s::integer[])
),
s AS (
    SELECT * FROM water_demand.area_irrigation_demand_summary({FN_ARGS})
)
SELECT round(sum(m.iwd_m3)::numeric, 1)::float8                         AS water_m3,
       round((sum(m.iwd_m3) * 1000)::numeric, 0)::float8                AS water_litres,
       round((sum(m.iwd_m3) * 264.172)::numeric, 0)::float8             AS water_us_gal,
       round((sum(m.iwd_m3) / 1233.48)::numeric, 2)::float8             AS water_acre_ft,
       round((sum(m.iwd_m3) / min(s.irrigated_area_m2) * 1000)::numeric, 1)::float8 AS applied_depth_mm,
       round(sum(m.irrigation_days)::numeric, 0)::float8                AS irrigation_days,
       round((sum(m.iwd_m3) / NULLIF(sum(m.irrigation_days), 0))::numeric, 1)::float8 AS avg_m3_per_irrigation_day,
       round(min(s.peak_flow_usgpm)::numeric, 1)::float8                AS peak_flow_us_gpm,
       round(min(s.peak_flow_lps)::numeric, 2)::float8                  AS peak_flow_l_per_s
FROM m CROSS JOIN s"""

BY_MONTH_SQL = f"""
SELECT month_name                                                  AS month,
       round(irrigation_days::numeric, 1)::float8                  AS irrigation_days,
       round(cmd::numeric, 1)::float8                              AS cmd_mm,
       round(precip_mm::numeric, 1)::float8                        AS precip_mm,
       round(iwd_mm::numeric, 1)::float8                           AS iwd_mm,
       round(adjusted_iwd_mm::numeric, 1)::float8                  AS adjusted_iwd_mm,
       any_iwd_estimated                                           AS iwd_estimated,
       round(iwd_m3::numeric, 1)::float8                           AS water_m3,
       round((iwd_m3 / NULLIF(irrigation_days, 0))::numeric, 1)::float8 AS m3_per_day
FROM water_demand.area_monthly_irrigation_demand({FN_ARGS})
WHERE month_num = ANY(%(months)s::integer[])
ORDER BY month_num"""


def calculate(pid=None, lon=None, lat=None, address=None, crop=None, irrigation=None, soil=None,
              cover_crop=False, months=None, season_start_day=None, season_end_day=None, year=None, irrigated_area_m2=None,
              method="point") -> ParcelWaterDemand:
    if method not in ("point", "weighted"):
        raise CalculatorError("method must be 'point' or 'weighted'")
    year = year or datetime.date.today().year  # the app uses the current year too
    report_months, season_start, season_end, period, season_text = irrigation_season(
        months, season_start_day, season_end_day, year)
    pid, address_match = resolve_address(pid, lon, lat, address)
    print(f"Calculating water demand for {pid or f'{lon}, {lat}'} in {year}, months {report_months}, "
          f"season {season_start}-{season_end}, method {method}")
    with connect() as conn:
        types = type_options(conn)
        crop_id = resolve_type(types.crops, crop, "crop type")
        irrig_id = resolve_type(types.irrigation_types, irrigation, "irrigation type")
        soil_id = resolve_type(types.soil_types, soil, "soil type")

        feature, others = find_parcel(conn, pid, lon, lat)
        if address_match:
            others += address_match.pids[1:]
        parcel = describe_parcel(conn, feature)
        area_m2 = irrigated_area_m2 if irrigated_area_m2 is not None else feature["properties"].get("FEATURE_AREA_SQM")
        params = {
            "geom": json.dumps(feature["geometry"]), "crop": crop_id, "irrig": irrig_id, "soil": soil_id,
            "cover_crop": cover_crop, "season_start": season_start, "season_end": season_end,
            "area_m2": None if area_m2 is None else float(area_m2), "method": method,
            # Only a clicked point is a sample point; for a PID the SQL uses a point inside the parcel.
            "lon": lon if pid is None else None, "lat": lat if pid is None else None,
            "year": year, "months": report_months,
        }

        summary = conn.execute(INPUTS_SQL, params).fetchone()
        if summary is None:
            raise CalculatorError("No climate data for this parcel: it is outside the 500 m climate grid, or in a "
                                  "cell with no data. Try method 'weighted' to use every cell it overlaps.")
        totals = conn.execute(TOTALS_SQL, params).fetchone()
        by_month = [MonthDemand(**row) for row in conn.execute(BY_MONTH_SQL, params)]

    if season_text is None:
        season_text = (f"{day_to_date(year, summary['default_season_start_day']):%d %b} - "
                       f"{day_to_date(year, summary['default_season_end_day']):%d %b %Y} (climate cell default)")

    notes = []
    if address_match:
        differences = f" (differences: {', '.join(address_match.differences)})" if address_match.differences else ""
        notes.append(f"The address was matched to {address_match.matched_address}{differences}, "
                     f"PID {address_match.pids[0]}.")
    if others:
        notes.append(f"{len(others) + 1} parcels matched; used the first. Others (PID): {', '.join(others)}")
    if summary["soil_is_default"]:
        notes.append("The climate cell's soil is unknown, so Sandy Loam (SL) was used. Pass soil to override.")
    estimated = [m.month for m in by_month if m.iwd_estimated]
    if estimated:
        notes.append(f"Irrigation water demand for {', '.join(estimated)} is estimated: these months are outside "
                     "the climate cell's default growing season, so it is scaled from the nearest month with data.")
    if pid is not None and method == "point":
        notes.append("The climate cell is the one under a point inside the parcel. Large parcels can span several "
                     "500 m cells; method 'weighted' uses all of them.")

    print(f"Water demand for {parcel.pid or f'{parcel.point_inside_lon_lat[0]}, {parcel.point_inside_lon_lat[1]}'} in {year}, "
          f"period {period}: {totals['water_m3']} m³ ({totals['water_litres']} L, {totals['water_us_gal']} US gal, "
          f"{totals['water_acre_ft']} acre-ft), applied depth {totals['applied_depth_mm']} mm, {totals['irrigation_days']} irrigation days, "
          f"avg {totals['avg_m3_per_irrigation_day']} m³/day, peak flow {totals['peak_flow_us_gpm']} US gpm ({totals['peak_flow_l_per_s']} L/s)")
    return ParcelWaterDemand(
        parcel=parcel,
        address_match=address_match,
        other_matching_pids=others,
        inputs=Inputs(
            method=summary["method"], climate_cells=summary["climate_cells"], climate_ids=summary["climateids"],
            crop=", ".join(summary["crop_ids"]), irrigation=", ".join(summary["irrig_ids"]),
            soil=", ".join(summary["soil_ids"]), soil_defaulted=summary["soil_is_default"], cover_crop=cover_crop,
            irrigated_area_m2=summary["irrigated_area_m2"], irrigated_area_ha=summary["irrigated_area_ha"],
            irrigation_season=season_text, year=year),
        water_demand=WaterDemand(period=period, **totals),
        by_month=by_month,
        notes=notes,
    )
