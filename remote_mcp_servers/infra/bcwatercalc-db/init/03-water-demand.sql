-- =============================================================================
-- BC Water Calculator: irrigation water demand for an area of land, in SQL.
--
-- The PHP backend (water-demand.php) only returns raw values for the 500 m x 500 m
-- climate cell under a point. The Angular frontend (ag-app/models/field.ts) turns
-- them into volumes. This script reproduces that frontend calculation:
--
--   adjusted_iwd_mm = iwd_mm * crop_cf * cover_crop_cf * soil_cf * irrig_cf
--   season_ratio    = irrigation days in the month (chosen season)
--                     / irrigation days in the month (cell's default growing season)
--   iwd_m3          = adjusted_iwd_mm * irrigated_area_m2 / 1000 * season_ratio
--   annual_iwd_m3   = sum of the 12 monthly iwd_m3
--   peak_flow_usgpm = peak_et * irrigated_area_acres
--
-- IWD = irrigation water demand, CMD = climatic moisture deficit, cf = conversion factor.
--
-- Everything is created in schema "water_demand". Re-running this script drops
-- and recreates that schema; the restored tables in "public" are not touched.
--
-- Examples (polygons and points are WGS84 lon/lat, SRID 4326):
--
--   -- Annual totals for a parcel, using the cell's default crop, soil and irrigation:
--   SELECT * FROM water_demand.area_irrigation_demand_summary(
--       ST_GeomFromGeoJSON('{"type":"Polygon","coordinates":[[...]]}'));
--
--   -- Month by month, with chosen inputs, spread over every cell the parcel overlaps:
--   SELECT * FROM water_demand.area_monthly_irrigation_demand(
--       ST_GeomFromText('POLYGON((...))', 4326),
--       p_crop_id => 'Apple', p_irrig_id => 'Drip', p_soil_id => 'L',
--       p_method  => 'weighted');
--
--   -- No polygon: a point plus an irrigated area (like typing an area into the app):
--   SELECT * FROM water_demand.area_irrigation_demand_summary(
--       NULL, p_sample_point => ST_SetSRID(ST_MakePoint(-119.48, 49.88), 4326),
--       p_irrigated_area_m2 => 20000);
-- =============================================================================

DROP SCHEMA IF EXISTS water_demand CASCADE;
CREATE SCHEMA water_demand;

-- -----------------------------------------------------------------------------
-- Option lists: the same rows crops.php, soils.php and irrigation-types.php return.
-- The ids are the values to pass as p_crop_id / p_soil_id / p_irrig_id.
-- -----------------------------------------------------------------------------

CREATE VIEW water_demand.crop_types AS
SELECT cropid AS id, cropid AS name, conversion_factor::double precision AS conversion_factor
FROM public.crop_conversion_factors;

CREATE VIEW water_demand.irrigation_types AS
SELECT irrigid AS id, irrigid AS name, conversion_factor::double precision AS conversion_factor
FROM public.irrigation_conversion_factors;

-- Only soils that have a conversion factor, as in SoilDAO.php.
CREATE VIEW water_demand.soil_types AS
SELECT dn.soilid AS id, dn.display_name AS name, cf.conversion_factor::double precision AS conversion_factor
FROM public.soil_display_names dn
JOIN public.soil_conversion_factors cf ON cf.soilid = dn.soilid;

-- -----------------------------------------------------------------------------
-- climate_cell: one row per 500 m cell that has data. Same values water-demand.php
-- returns, plus the cell geometry. Filter it spatially, e.g.
--   WHERE ST_Intersects(geom, ST_SetSRID(ST_MakePoint(lon, lat), 4326))
-- -----------------------------------------------------------------------------

CREATE VIEW water_demand.climate_cell AS
SELECT
    cm.id,
    wlv.climateid,
    cm.geom,
    wlv.cropid  AS default_crop_id,
    wlv.irrigid AS default_irrig_id,
    wlv.soilid  AS default_soil_id,
    sdn.display_name AS soil_display_name,
    wlv.peak_et::double precision          AS peak_et,
    wlv.standardized_iwd::double precision AS standardized_annual_iwd_mm,
    wlv.standardized_growing_season_length,
    wlv.growing_season_start_day,
    wlv.growing_season_end_day,
    ARRAY[wlv.iwd_1, wlv.iwd_2, wlv.iwd_3, wlv.iwd_4, wlv.iwd_5, wlv.iwd_6,
          wlv.iwd_7, wlv.iwd_8, wlv.iwd_9, wlv.iwd_10, wlv.iwd_11, wlv.iwd_12]::double precision[] AS iwd_mm_by_month,
    ARRAY[wlv.cmd_1, wlv.cmd_2, wlv.cmd_3, wlv.cmd_4, wlv.cmd_5, wlv.cmd_6,
          wlv.cmd_7, wlv.cmd_8, wlv.cmd_9, wlv.cmd_10, wlv.cmd_11, wlv.cmd_12]::double precision[] AS cmd_by_month,
    -- 12 values; a missing month is 0, as in WaterDemandGridCell::setPrecipByMonthJson
    ARRAY(SELECT COALESCE(p.prec, 0)::double precision
          FROM generate_series(1, 12) AS m(month_num)
          LEFT JOIN public.precipitation p
                 ON p.climateid = wlv.climateid AND p.monthnumber = m.month_num
          ORDER BY m.month_num) AS precip_mm_by_month
FROM public.full_bc_climate_mesh cm
JOIN public.awdm_water_license_values wlv ON wlv.climateid = cm.climateid
LEFT JOIN public.soil_display_names sdn ON sdn.soilid = wlv.soilid
WHERE wlv.peak_et <> 0 OR wlv.standardized_iwd <> 0;

-- climate_cell_monthly: the same per-cell data, one row per month.
CREATE VIEW water_demand.climate_cell_monthly AS
SELECT
    wlv.climateid,
    m.month_num,
    to_char(make_date(2001, m.month_num, 1), 'FMMonth') AS month_name,
    m.iwd_mm::double precision AS iwd_mm,
    m.cmd::double precision    AS cmd,
    COALESCE(p.prec, 0)::double precision AS precip_mm
FROM public.awdm_water_license_values wlv
CROSS JOIN LATERAL (VALUES
    (1, wlv.iwd_1, wlv.cmd_1),   (2, wlv.iwd_2, wlv.cmd_2),   (3, wlv.iwd_3, wlv.cmd_3),
    (4, wlv.iwd_4, wlv.cmd_4),   (5, wlv.iwd_5, wlv.cmd_5),   (6, wlv.iwd_6, wlv.cmd_6),
    (7, wlv.iwd_7, wlv.cmd_7),   (8, wlv.iwd_8, wlv.cmd_8),   (9, wlv.iwd_9, wlv.cmd_9),
    (10, wlv.iwd_10, wlv.cmd_10), (11, wlv.iwd_11, wlv.cmd_11), (12, wlv.iwd_12, wlv.cmd_12)
) AS m(month_num, iwd_mm, cmd)
LEFT JOIN public.precipitation p ON p.climateid = wlv.climateid AND p.monthnumber = m.month_num
WHERE wlv.peak_et <> 0 OR wlv.standardized_iwd <> 0;

-- -----------------------------------------------------------------------------
-- Date helpers (IrrigationSeason.getNumIrrigationDaysInMonth and
-- getNearestMonthInGrowingSeason). Days are day-of-year numbers in p_year.
-- -----------------------------------------------------------------------------

-- Days of month p_month that fall inside [p_season_start_day, p_season_end_day].
CREATE FUNCTION water_demand.irrigation_days_in_month(
    p_year integer, p_month integer, p_season_start_day integer, p_season_end_day integer)
RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
    SELECT GREATEST(0,
        LEAST(extract(doy FROM make_date(p_year, p_month, 1) + interval '1 month' - interval '1 day')::integer,
              p_season_end_day)
      - GREATEST(extract(doy FROM make_date(p_year, p_month, 1))::integer, p_season_start_day)
      + 1)
$$;

-- Month (1-12) containing a day of year. Day 0 is 31 December of the previous
-- year (month 12), matching moment().dayOfYear(0).
CREATE FUNCTION water_demand.month_of_day_of_year(p_year integer, p_day_of_year integer)
RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
    SELECT extract(month FROM make_date(p_year, 1, 1) + (p_day_of_year - 1))::integer
$$;

-- -----------------------------------------------------------------------------
-- cell_monthly_irrigation_demand: the core calculation for one climate cell,
-- 12 rows. Port of Field._updateMonthlyWaterDemand().
--
--   p_crop_id / p_irrig_id / p_soil_id  NULL = the cell's default, as the app does.
--       A cell soil of 'default', or one with no conversion factor (e.g. 'R'), is
--       replaced by Sandy Loam 'SL' and soil_is_default is true.
--   p_has_cover_crop    only affects Grape with Drip (x1.85) or Sprinkler (x1.45).
--   p_season_start_day / p_season_end_day  irrigation season as day of year;
--       NULL = the cell's default growing season.
--   p_year  year used for month boundaries; NULL = current year, as the app does.
-- -----------------------------------------------------------------------------

CREATE FUNCTION water_demand.cell_monthly_irrigation_demand(
    p_climateid         text,
    p_irrigated_area_m2 double precision,
    p_crop_id           text    DEFAULT NULL,
    p_irrig_id          text    DEFAULT NULL,
    p_soil_id           text    DEFAULT NULL,
    p_has_cover_crop    boolean DEFAULT false,
    p_season_start_day  integer DEFAULT NULL,
    p_season_end_day    integer DEFAULT NULL,
    p_year              integer DEFAULT NULL)
RETURNS TABLE (
    climateid               text,
    month_num               integer,
    month_name              text,
    irrigated_area_m2       double precision,
    crop_id                 text,
    irrig_id                text,
    soil_id                 text,
    soil_is_default         boolean,
    crop_cf                 double precision,
    irrig_cf                double precision,
    soil_cf                 double precision,
    cover_crop_cf           double precision,
    cmd                     double precision,
    iwd_mm                  double precision,
    iwd_mm_is_estimated     boolean,
    irrigation_days         integer,
    default_irrigation_days integer,
    season_ratio            double precision,
    adjusted_iwd_mm         double precision,
    iwd_m3                  double precision)
LANGUAGE plpgsql STABLE
AS $$
#variable_conflict use_column
BEGIN
    -- Explicit ids must exist; water-demand.php rejects unknown ids the same way.
    IF p_crop_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.crop_conversion_factors c WHERE c.cropid = p_crop_id) THEN
        RAISE EXCEPTION 'Could not find cropId ''%''', p_crop_id;
    END IF;
    IF p_irrig_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.irrigation_conversion_factors i WHERE i.irrigid = p_irrig_id) THEN
        RAISE EXCEPTION 'Could not find irrigId ''%''', p_irrig_id;
    END IF;
    IF p_soil_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM public.soil_conversion_factors s WHERE s.soilid = p_soil_id) THEN
        RAISE EXCEPTION 'Could not find soilId ''%''', p_soil_id;
    END IF;

    RETURN QUERY
    WITH cell AS (
        SELECT
            wlv.climateid,
            COALESCE(p_crop_id,  wlv.cropid)  AS use_crop_id,
            COALESCE(p_irrig_id, wlv.irrigid) AS use_irrig_id,
            COALESCE(p_soil_id,  wlv.soilid)  AS requested_soil_id,
            wlv.growing_season_start_day::integer AS default_start,
            wlv.growing_season_end_day::integer   AS default_end,
            COALESCE(p_season_start_day, wlv.growing_season_start_day)::integer AS season_start,
            COALESCE(p_season_end_day,   wlv.growing_season_end_day)::integer   AS season_end,
            COALESCE(p_year, extract(year FROM current_date)::integer) AS yr,
            ARRAY[wlv.iwd_1, wlv.iwd_2, wlv.iwd_3, wlv.iwd_4, wlv.iwd_5, wlv.iwd_6,
                  wlv.iwd_7, wlv.iwd_8, wlv.iwd_9, wlv.iwd_10, wlv.iwd_11, wlv.iwd_12]::double precision[] AS iwd,
            ARRAY[wlv.cmd_1, wlv.cmd_2, wlv.cmd_3, wlv.cmd_4, wlv.cmd_5, wlv.cmd_6,
                  wlv.cmd_7, wlv.cmd_8, wlv.cmd_9, wlv.cmd_10, wlv.cmd_11, wlv.cmd_12]::double precision[] AS cmd
        FROM public.awdm_water_license_values wlv
        WHERE wlv.climateid = p_climateid
          AND (wlv.peak_et <> 0 OR wlv.standardized_iwd <> 0)
    ),
    soil AS (
        SELECT
            cell.*,
            CASE WHEN cell.requested_soil_id <> 'default'
                      AND EXISTS (SELECT 1 FROM public.soil_conversion_factors s
                                  WHERE s.soilid = cell.requested_soil_id)
                 THEN cell.requested_soil_id
                 ELSE 'SL'
            END AS use_soil_id
        FROM cell
    ),
    factors AS (
        SELECT
            soil.*,
            cc.conversion_factor::double precision AS c_crop_cf,
            ic.conversion_factor::double precision AS c_irrig_cf,
            sc.conversion_factor::double precision AS c_soil_cf,
            (CASE WHEN p_has_cover_crop AND soil.use_crop_id = 'Grape' THEN
                 CASE soil.use_irrig_id WHEN 'Drip' THEN 1.85 WHEN 'Sprinkler' THEN 1.45 ELSE 1 END
             ELSE 1 END)::double precision AS c_cover_crop_cf,
            water_demand.month_of_day_of_year(soil.yr, soil.default_start) AS default_start_month,
            water_demand.month_of_day_of_year(soil.yr, soil.default_end)   AS default_end_month
        FROM soil
        JOIN public.crop_conversion_factors       cc ON cc.cropid  = soil.use_crop_id
        JOIN public.irrigation_conversion_factors ic ON ic.irrigid = soil.use_irrig_id
        JOIN public.soil_conversion_factors       sc ON sc.soilid  = soil.use_soil_id
    ),
    months AS (
        SELECT
            f.*,
            m.mnum,
            water_demand.irrigation_days_in_month(f.yr, m.mnum, f.season_start,  f.season_end)  AS days_chosen,
            water_demand.irrigation_days_in_month(f.yr, m.mnum, f.default_start, f.default_end) AS days_default,
            CASE WHEN m.mnum < f.default_start_month THEN f.default_start_month
                 WHEN m.mnum > f.default_end_month   THEN f.default_end_month
                 ELSE m.mnum
            END AS nearest_month
        FROM factors f
        CROSS JOIN generate_series(1, 12) AS m(mnum)
    ),
    estimated AS (
        -- A month outside the default season but inside the chosen season (never
        -- January) has no IWD data. The app estimates it from the nearest month
        -- that has data: iwd = nearest_iwd / nearest_cmd * this_cmd.
        SELECT
            mo.*,
            (mo.days_default = 0 AND mo.days_chosen > 0 AND mo.mnum > 1) AS is_est
        FROM months mo
    ),
    base AS (
        SELECT
            e.*,
            CASE WHEN e.is_est
                 THEN GREATEST(0, COALESCE(
                          e.iwd[e.nearest_month] / NULLIF(e.cmd[e.nearest_month], 0) * e.cmd[e.mnum], 0))
                 ELSE e.iwd[e.mnum]
            END AS base_iwd_mm,
            CASE WHEN e.is_est
                 THEN water_demand.irrigation_days_in_month(e.yr, e.nearest_month, e.default_start, e.default_end)
                 ELSE e.days_default
            END AS base_default_days
        FROM estimated e
    ),
    result AS (
        SELECT
            b.*,
            CASE WHEN b.base_default_days > 0
                 THEN b.days_chosen::double precision / b.base_default_days
                 ELSE 0
            END AS ratio,
            b.base_iwd_mm * b.c_crop_cf * b.c_cover_crop_cf * b.c_soil_cf * b.c_irrig_cf AS adj_iwd_mm
        FROM base b
    )
    SELECT
        r.climateid,
        r.mnum,
        to_char(make_date(2001, r.mnum, 1), 'FMMonth'),
        p_irrigated_area_m2,
        r.use_crop_id,
        r.use_irrig_id,
        r.use_soil_id,
        r.use_soil_id <> r.requested_soil_id,
        r.c_crop_cf,
        r.c_irrig_cf,
        r.c_soil_cf,
        r.c_cover_crop_cf,
        r.cmd[r.mnum],
        r.base_iwd_mm,
        r.is_est,
        r.days_chosen,
        r.base_default_days,
        r.ratio,
        r.adj_iwd_mm,
        r.adj_iwd_mm * p_irrigated_area_m2 / 1000 * r.ratio
    FROM result r
    ORDER BY r.mnum;
END;
$$;

-- -----------------------------------------------------------------------------
-- area_climate_cells: which climate cell(s) an area uses, and how much irrigated
-- area each one gets.
--
--   p_method 'point'    (default) How the app works: ONE cell, the one under a
--                       sample point, applied to the whole irrigated area. The app
--                       uses the clicked point for a cadastral parcel, or the
--                       average of the polygon's vertices for a drawn area. Pass
--                       that as p_sample_point to match the app exactly; otherwise
--                       ST_PointOnSurface(p_area) is used.
--   p_method 'weighted' Every cell the polygon overlaps, each given a share of the
--                       irrigated area in proportion to its overlap. Better for
--                       parcels that span several 500 m cells.
--
--   p_irrigated_area_m2  NULL = the polygon's geodesic area.
--   p_area may be NULL when p_sample_point and p_irrigated_area_m2 are both given.
--   Geometries with SRID 0 are taken as 4326; other SRIDs are transformed.
-- -----------------------------------------------------------------------------

CREATE FUNCTION water_demand.area_climate_cells(
    p_area              geometry,
    p_method            text             DEFAULT 'point',
    p_sample_point      geometry         DEFAULT NULL,
    p_irrigated_area_m2 double precision DEFAULT NULL)
RETURNS TABLE (
    climateid         text,
    total_area_m2     double precision,
    covered_area_m2   double precision,
    overlap_area_m2   double precision,
    irrigated_area_m2 double precision)
LANGUAGE plpgsql STABLE
AS $$
#variable_conflict use_column
DECLARE
    v_area      geometry;
    v_point     geometry;
    v_total_m2  double precision;
    v_irrig_m2  double precision;
BEGIN
    IF p_method NOT IN ('point', 'weighted') THEN
        RAISE EXCEPTION 'p_method must be ''point'' or ''weighted'', got ''%''', p_method;
    END IF;

    v_area := CASE
        WHEN p_area IS NULL       THEN NULL
        WHEN ST_SRID(p_area) = 0  THEN ST_SetSRID(p_area, 4326)
        WHEN ST_SRID(p_area) <> 4326 THEN ST_Transform(p_area, 4326)
        ELSE p_area END;
    IF v_area IS NOT NULL AND NOT ST_IsValid(v_area) THEN
        v_area := ST_MakeValid(v_area);
    END IF;

    v_point := CASE
        WHEN p_sample_point IS NULL      THEN NULL
        WHEN ST_SRID(p_sample_point) = 0 THEN ST_SetSRID(p_sample_point, 4326)
        WHEN ST_SRID(p_sample_point) <> 4326 THEN ST_Transform(p_sample_point, 4326)
        ELSE p_sample_point END;

    IF v_area IS NULL AND (v_point IS NULL OR p_irrigated_area_m2 IS NULL) THEN
        RAISE EXCEPTION 'Give p_area, or both p_sample_point and p_irrigated_area_m2';
    END IF;
    IF v_area IS NULL AND p_method = 'weighted' THEN
        RAISE EXCEPTION 'p_method ''weighted'' needs p_area';
    END IF;

    v_total_m2 := ST_Area(v_area::geography);
    v_irrig_m2 := COALESCE(p_irrigated_area_m2, v_total_m2);

    IF p_method = 'point' THEN
        v_point := COALESCE(v_point, ST_PointOnSurface(v_area));
        RETURN QUERY
        SELECT cc.climateid, v_total_m2, NULL::double precision, NULL::double precision, v_irrig_m2
        FROM water_demand.climate_cell cc
        WHERE ST_Intersects(cc.geom, v_point)
        ORDER BY cc.id
        LIMIT 1;
    ELSE
        RETURN QUERY
        WITH cell_overlap AS (
            SELECT cc.climateid,
                   ST_Area(ST_Intersection(cc.geom, v_area)::geography) AS ov_m2
            FROM water_demand.climate_cell cc
            WHERE ST_Intersects(cc.geom, v_area)
        ),
        nonzero AS (
            SELECT o.climateid, o.ov_m2, sum(o.ov_m2) OVER () AS cov_m2
            FROM cell_overlap o
            WHERE o.ov_m2 > 0
        )
        SELECT n.climateid, v_total_m2, n.cov_m2, n.ov_m2, v_irrig_m2 * n.ov_m2 / n.cov_m2
        FROM nonzero n
        ORDER BY n.climateid;
    END IF;
END;
$$;

-- -----------------------------------------------------------------------------
-- area_monthly_irrigation_demand: 12 rows for an area. With 'weighted', per-mm
-- values are area-weighted averages across cells and iwd_m3 is the total.
-- -----------------------------------------------------------------------------

CREATE FUNCTION water_demand.area_monthly_irrigation_demand(
    p_area              geometry,
    p_crop_id           text             DEFAULT NULL,
    p_irrig_id          text             DEFAULT NULL,
    p_soil_id           text             DEFAULT NULL,
    p_has_cover_crop    boolean          DEFAULT false,
    p_season_start_day  integer          DEFAULT NULL,
    p_season_end_day    integer          DEFAULT NULL,
    p_irrigated_area_m2 double precision DEFAULT NULL,
    p_method            text             DEFAULT 'point',
    p_sample_point      geometry         DEFAULT NULL,
    p_year              integer          DEFAULT NULL)
RETURNS TABLE (
    month_num           integer,
    month_name          text,
    irrigated_area_m2   double precision,
    climate_cells       integer,
    cmd                 double precision,
    iwd_mm              double precision,
    adjusted_iwd_mm     double precision,
    any_iwd_estimated   boolean,
    irrigation_days     double precision,
    precip_mm           double precision,
    applied_depth_mm    double precision,
    iwd_m3              double precision)
LANGUAGE sql STABLE
AS $$
    WITH cells AS (
        SELECT * FROM water_demand.area_climate_cells(p_area, p_method, p_sample_point, p_irrigated_area_m2)
    ),
    d AS (
        SELECT m.*, COALESCE(p.prec, 0)::double precision AS precip
        FROM cells c
        CROSS JOIN LATERAL water_demand.cell_monthly_irrigation_demand(
            c.climateid, c.irrigated_area_m2, p_crop_id, p_irrig_id, p_soil_id,
            p_has_cover_crop, p_season_start_day, p_season_end_day, p_year) m
        LEFT JOIN public.precipitation p ON p.climateid = m.climateid AND p.monthnumber = m.month_num
    )
    SELECT
        d.month_num,
        min(d.month_name),
        sum(d.irrigated_area_m2),
        count(*)::integer,
        sum(d.cmd             * d.irrigated_area_m2) / NULLIF(sum(d.irrigated_area_m2), 0),
        sum(d.iwd_mm          * d.irrigated_area_m2) / NULLIF(sum(d.irrigated_area_m2), 0),
        sum(d.adjusted_iwd_mm * d.irrigated_area_m2) / NULLIF(sum(d.irrigated_area_m2), 0),
        bool_or(d.iwd_mm_is_estimated),
        sum(d.irrigation_days * d.irrigated_area_m2) / NULLIF(sum(d.irrigated_area_m2), 0),
        sum(d.precip          * d.irrigated_area_m2) / NULLIF(sum(d.irrigated_area_m2), 0),
        sum(d.iwd_m3) / NULLIF(sum(d.irrigated_area_m2), 0) * 1000,
        sum(d.iwd_m3)
    FROM d
    GROUP BY d.month_num
    ORDER BY d.month_num
$$;

-- -----------------------------------------------------------------------------
-- area_irrigation_demand_summary: one row of annual totals for an area.
--
--   annual_iwd_m3        what the app shows as annual irrigation water demand
--   applied_depth_mm     annual_iwd_m3 spread over the irrigated area
--   standardized_adjusted_annual_iwd_mm
--                        Field.getAdjustedAnnualIwdMm(): standardized annual IWD
--                        x conversion factors, rounded; ignores the chosen season
--   peak_flow_usgpm      Field._calcPeakFlowRateInDisplayUnit(): peak_et x acres
-- -----------------------------------------------------------------------------

CREATE FUNCTION water_demand.area_irrigation_demand_summary(
    p_area              geometry,
    p_crop_id           text             DEFAULT NULL,
    p_irrig_id          text             DEFAULT NULL,
    p_soil_id           text             DEFAULT NULL,
    p_has_cover_crop    boolean          DEFAULT false,
    p_season_start_day  integer          DEFAULT NULL,
    p_season_end_day    integer          DEFAULT NULL,
    p_irrigated_area_m2 double precision DEFAULT NULL,
    p_method            text             DEFAULT 'point',
    p_sample_point      geometry         DEFAULT NULL,
    p_year              integer          DEFAULT NULL)
RETURNS TABLE (
    method                              text,
    total_area_m2                       double precision,
    irrigated_area_m2                   double precision,
    covered_fraction                    double precision,
    climate_cells                       integer,
    climateids                          text[],
    crop_ids                            text[],
    irrig_ids                           text[],
    soil_ids                            text[],
    soil_is_default                     boolean,
    annual_iwd_m3                       double precision,
    annual_iwd_acre_ft                  double precision,
    applied_depth_mm                    double precision,
    standardized_adjusted_annual_iwd_mm double precision,
    peak_flow_usgpm                     double precision,
    peak_flow_lps                       double precision)
LANGUAGE sql STABLE
AS $$
    WITH cells AS (
        SELECT * FROM water_demand.area_climate_cells(p_area, p_method, p_sample_point, p_irrigated_area_m2)
    ),
    per_cell AS (
        SELECT
            c.climateid,
            c.total_area_m2,
            c.covered_area_m2,
            c.irrigated_area_m2 AS cell_area_m2,
            sum(m.iwd_m3)       AS cell_iwd_m3,
            min(m.crop_id)      AS crop_id,
            min(m.irrig_id)     AS irrig_id,
            min(m.soil_id)      AS soil_id,
            bool_or(m.soil_is_default) AS soil_is_default,
            max(m.crop_cf * m.cover_crop_cf * m.irrig_cf * m.soil_cf) AS factor
        FROM cells c
        CROSS JOIN LATERAL water_demand.cell_monthly_irrigation_demand(
            c.climateid, c.irrigated_area_m2, p_crop_id, p_irrig_id, p_soil_id,
            p_has_cover_crop, p_season_start_day, p_season_end_day, p_year) m
        GROUP BY c.climateid, c.total_area_m2, c.covered_area_m2, c.irrigated_area_m2
    )
    SELECT
        p_method,
        min(pc.total_area_m2),
        sum(pc.cell_area_m2),
        min(pc.covered_area_m2) / NULLIF(min(pc.total_area_m2), 0),
        count(*)::integer,
        array_agg(pc.climateid ORDER BY pc.climateid),
        array_agg(DISTINCT pc.crop_id),
        array_agg(DISTINCT pc.irrig_id),
        array_agg(DISTINCT pc.soil_id),
        bool_or(pc.soil_is_default),
        sum(pc.cell_iwd_m3),
        sum(pc.cell_iwd_m3) / 1233.48,
        sum(pc.cell_iwd_m3) / NULLIF(sum(pc.cell_area_m2), 0) * 1000,
        -- floor(x + 0.5) rounds halves up like JavaScript's Math.round
        sum(floor(w.standardized_iwd * pc.factor + 0.5) * pc.cell_area_m2) / NULLIF(sum(pc.cell_area_m2), 0),
        sum(w.peak_et * pc.cell_area_m2 / 4046.86),
        sum(w.peak_et * pc.cell_area_m2 / 4046.86) / 15.8503
    FROM per_cell pc
    JOIN public.awdm_water_license_values w ON w.climateid = pc.climateid
    HAVING count(*) > 0
$$;

-- -----------------------------------------------------------------------------
-- Let the read-only app role use all of this.
-- -----------------------------------------------------------------------------

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'awlc') THEN
        GRANT USAGE ON SCHEMA water_demand TO awlc;
        GRANT SELECT ON ALL TABLES IN SCHEMA water_demand TO awlc;
        GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA water_demand TO awlc;
    END IF;
END
$$;
