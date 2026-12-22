"""Results the MCP tools return. Field names and units follow bcwatercalc's db/scripts/parcel_water_demand.py."""
from pydantic import BaseModel, Field


class TypeOption(BaseModel):
    id: str = Field(description="Value to pass as crop, irrigation or soil")
    name: str
    conversion_factor: float = Field(description="Multiplier applied to the climate cell's irrigation water demand")


class TypeOptions(BaseModel):
    crops: list[TypeOption]
    irrigation_types: list[TypeOption]
    soil_types: list[TypeOption]


class Parcel(BaseModel):
    pid: str | None = Field(description="Parcel identifier (9 digits); some Crown parcels have only a PIN")
    pin: str | None = Field(description="Parcel identification number, for parcels without a PID")
    parcel_class: str | None
    owner_type: str | None
    feature_area_m2: float | None = Field(description="Area recorded in ParcelMap BC")
    polygon_area_m2: float = Field(description="Geodesic area of the parcel outline")
    geometry_type: str
    vertices: int
    point_inside_lon_lat: list[float] = Field(description="A point guaranteed to be inside the parcel [lon, lat]")


class AddressMatch(BaseModel):
    matched_address: str = Field(description="The address the BC Address Geocoder matched; confirm it is the one meant")
    score: int = Field(description="Match score out of 100")
    match_precision: str = Field(description="UNIT, SITE, OCCUPANT or CIVIC_NUMBER")
    differences: list[str] = Field(description="How the address given differs from the match, e.g. 'UNIT_NUMBER "
                                               "notMatched'; empty when it matched cleanly")
    pids: list[str] = Field(description="Parcels at the address; the first is used")


class ParcelLookup(BaseModel):
    parcel: Parcel
    address_match: AddressMatch | None = Field(None, description="How the address was matched, when one was given")
    other_matching_pids: list[str] = Field(description="Other parcels that matched; the first match is used")
    geometry: dict | None = Field(None, description="Parcel outline as GeoJSON (WGS84), when requested")


class Inputs(BaseModel):
    method: str = Field(description="point = one climate cell, as the app does; weighted = every cell the parcel overlaps")
    climate_cells: int
    climate_ids: list[str]
    crop: str
    irrigation: str
    soil: str
    soil_defaulted: bool = Field(description="True when the cell's soil is unknown and Sandy Loam (SL) was used")
    cover_crop: bool
    irrigated_area_m2: float
    irrigated_area_ha: float
    irrigation_season: str
    year: int


class WaterDemand(BaseModel):
    period: str = Field(description="The months the totals cover")
    water_m3: float
    water_litres: float
    water_us_gal: float
    water_acre_ft: float
    applied_depth_mm: float = Field(description="Total water spread over the irrigated area")
    irrigation_days: float
    avg_m3_per_irrigation_day: float | None
    peak_flow_us_gpm: float = Field(description="Peak flow rate in US gallons per minute")
    peak_flow_l_per_s: float = Field(description="Peak flow rate in litres per second")


class MonthDemand(BaseModel):
    month: str
    irrigation_days: float
    cmd_mm: float = Field(description="Climatic moisture deficit")
    precip_mm: float
    iwd_mm: float = Field(description="Irrigation water demand from the climate cell, before conversion factors")
    adjusted_iwd_mm: float = Field(description="iwd_mm x crop, cover crop, soil and irrigation conversion factors")
    iwd_estimated: bool = Field(description="Month is outside the cell's default growing season, so its IWD was "
                                            "estimated from the nearest month that has data")
    water_m3: float
    m3_per_day: float | None


class ParcelWaterDemand(BaseModel):
    parcel: Parcel
    address_match: AddressMatch | None = Field(None, description="How the address was matched, when one was given")
    other_matching_pids: list[str]
    inputs: Inputs
    water_demand: WaterDemand
    by_month: list[MonthDemand]
    notes: list[str]
