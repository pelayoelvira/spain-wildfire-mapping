"""DuckDB database over the harmonised GeoParquet tables + territorial aggregates.

The database holds only views: the data stay in the GeoParquet files of
data/interim/ and data/processed/ (and the IGN boundaries in data/raw/), and DuckDB
reads them on each query, with partition pruning on `year` and `province`.

Outputs:
- data/wildfires.duckdb: views fires, fire_municipality, fire_firms, hotspots,
  buildings, buildings_overture, buildings_exposed, fire_exposure,
  overture_exposed, fire_severity, fires_final (final table with every source), ccaa,
  provinces, municipalities;
- data/processed/aggregates/, for three levels (ccaa, province, municipality):
  <level>_year.{parquet,csv}: one row per unit and year;
  <level>.{parquet,csv}: one row per unit with the 2017-2025 totals, incl. the land
  burnt at least once (GeoParquet with its polygon; the CSV without it).
  Communities and provinces: every unit and year (zeros included). Municipalities:
  only the units with activity (burnt hectares, fires, hotspots or exposed buildings).

Counting rules: a fire counts once, in its main unit (most hectares; at municipality
level the main real municipality, so the 2 fires that burnt only shared land are not
counted there); hectares, hotspots and exposed buildings count where they are.
A building counts once per unit and year, and once in the 2017-2025 totals (so the
total can be lower than the sum of the years); if it is inside one fire and within
100 m of another, it counts as inside. Dwellings are added per building, not per pair.

Run: pixi run python -m src.storage.database
"""

import logging
import time
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd

from src import config

log = logging.getLogger(__name__)

UNASSIGNED_CCAA = "20"  # "Territorios no asociados" (Gibraltar, African islets): no fire there


def parquet(path: Path, partition: str | None = None, ptype: str = "VARCHAR") -> str:
    """read_parquet() call for a file, or for a hive-partitioned folder."""
    if partition is None:
        return f"read_parquet('{path}')"
    return (f"read_parquet('{path}/*/*.parquet', hive_partitioning = true, "
            f"hive_types = {{'{partition}': {ptype}}})")


def boundary_view(level: str) -> str:
    """IGN units with their codes split, geometry repaired and labelled EPSG:4326.

    nationalCode = 34 + community (2) + province (2) + unit (5), padded to 11
    characters as in Phase 3.1. ETRS89 (4258) -> WGS84 (4326) is a null
    transformation in PROJ (< 1 m), but DuckDB refuses to compare geometries
    with different CRS, so the transformation is written explicitly.
    """
    return f"""
        SELECT lpad(nationalCode::VARCHAR, 11, '0') AS national_code,
               lpad(nationalCode::VARCHAR, 11, '0')[3:4] AS ccaa_code,
               lpad(nationalCode::VARCHAR, 11, '0')[5:6] AS province_code,
               lpad(nationalCode::VARCHAR, 11, '0')[7:11] AS unit_code,
               text AS name,
               ST_SetCRS(ST_MakeValid(ST_Transform(geometry, '{config.BOUNDARIES_CRS}',
                         '{config.CRS_STORAGE}', always_xy := true)), '{config.CRS_STORAGE}')
                   AS geometry,
               -- equal-area projection: same measure for every community (see config)
               ST_Area(ST_Transform(geometry, '{config.BOUNDARIES_CRS}',
                       '{config.CRS_EQUAL_AREA}', always_xy := true)) / 1e6 AS area_km2
        FROM {parquet(config.BOUNDARIES_DIR / f'{level}.parquet')}"""


def build_database(db_file: Path = config.DATABASE_FILE) -> Path:
    """Create the DuckDB database from scratch with one view per table."""
    if db_file.exists():
        db_file.unlink()  # only views: rebuilding it is instant
    views = {
        "fires": parquet(config.FIRES_DIR, "year", "INTEGER"),
        "fire_municipality": parquet(config.FIRE_MUNICIPALITY_FILE),
        "fire_firms": parquet(config.FIRE_FIRMS_FILE),
        "hotspots": parquet(config.HOTSPOTS_DIR, "year", "INTEGER"),
        "buildings": parquet(config.BUILDINGS_DIR, "province"),
        "buildings_overture": parquet(config.BUILDINGS_OVERTURE_FILE),
        "buildings_exposed": parquet(config.EXPOSURE_DIR / "buildings_exposed", "year", "INTEGER"),
        "fire_exposure": parquet(config.EXPOSURE_DIR / "fire_exposure.parquet"),
        "overture_exposed": parquet(config.EXPOSURE_DIR / "overture_exposed.parquet"),
        "fire_severity": parquet(config.FIRE_SEVERITY_FILE),
        "fires_final": parquet(config.FINAL_FIRES_DIR, "year", "INTEGER"),
    }
    with duckdb.connect(str(db_file)) as con:
        con.sql("INSTALL spatial; LOAD spatial")
        for name, source in views.items():
            con.sql(f"CREATE VIEW {name} AS SELECT * FROM {source}")
        con.sql(f"CREATE VIEW ccaa AS SELECT * EXCLUDE (province_code, unit_code) "
                f"FROM ({boundary_view('community')}) WHERE ccaa_code <> '{UNASSIGNED_CCAA}'")
        con.sql(f"CREATE VIEW provinces AS SELECT * EXCLUDE (unit_code) "
                f"FROM ({boundary_view('province')})")
        # unit kind from the code, as in Phase 3.1: 53xxx shared land, 54xxx unassigned
        con.sql(f"""CREATE VIEW municipalities AS SELECT *,
                    CASE unit_code[1:2] WHEN '53' THEN 'shared' WHEN '54' THEN 'unassigned'
                         ELSE 'municipality' END AS unit_kind
                    FROM ({boundary_view('municipality')})""")
        for name in [*views, "ccaa", "provinces", "municipalities"]:
            n = con.sql(f"SELECT count(*) FROM {name}").fetchall()[0][0]
            log.info("View %-18s %10d rows", name, n)
    return db_file


OVERTURE_IN = "(" + ", ".join(f"'{p}'" for p in config.OVERTURE_PROVINCES) + ")"

# key = unit code in every table; main = the fires column with the fire's main unit;
# all_units = every unit and year in the output (zeros), else only units with activity;
# overture = units where the Overture contrast was measured (empty elsewhere)
LEVELS = {
    "ccaa": {"key": "ccaa_code", "name": "ccaa_name", "units": "ccaa", "main": "ccaa_code",
             "all_units": True, "extra": [],
             "overture": f"u.ccaa_code IN (SELECT ccaa_code FROM provinces "
                         f"WHERE province_code IN {OVERTURE_IN})"},
    "province": {"key": "province_code", "name": "province_name", "units": "provinces",
                 "main": "province_code", "all_units": True, "extra": ["ccaa_code"],
                 "overture": f"u.province_code IN {OVERTURE_IN}"},
    "municipality": {"key": "unit_code", "name": "unit_name", "units": "municipalities",
                     "main": "main_ine_code", "all_units": False,
                     "extra": ["ccaa_code", "province_code", "unit_kind"],
                     "overture": f"u.province_code IN {OVERTURE_IN}"},
}


def aggregate_sql(level: str, by_year: bool) -> str:
    """One query for every level: per unit and year, or per unit for 2017-2025.

    The same counts work for both because each fire has one year; only the exposed
    buildings need care: they are first reduced to one row per building (and year),
    so a building near several fires counts once and "inside" wins.
    """
    lv = LEVELS[level]
    key = lv["key"]
    yr = ", year" if by_year else ""
    if lv["all_units"]:
        years = (f" CROSS JOIN range({config.YEAR_START}, {config.YEAR_END} + 1) y(year)"
                 if by_year else "")
        grid = f"SELECT u.{key} AS k{yr} FROM {lv['units']} u{years}"
    else:  # only units with activity
        grid = " UNION ".join(f"SELECT k{yr} FROM {t}" for t in ["main", "burnt", "spots", "expo"])
    extra = "".join(f"u.{c}, " for c in lv["extra"])
    totals = "" if by_year else f"""
       coalesce(ever.ever_burnt_ha, 0) AS ever_burnt_ha,
       100 * coalesce(ever.ever_burnt_ha, 0) / (100 * u.area_km2) AS pct_area_ever_burnt,
       ST_AsWKB(u.geometry) AS geometry,"""
    ever = "" if by_year else f""",
ever AS (  -- union of the perimeters (land burnt at least once), cut by municipalities
    SELECT m.{key} AS k,
           ST_Area(ST_Transform(ST_Union_Agg(ST_Intersection(f.geometry, m.geometry)),
                   '{config.CRS_STORAGE}', '{config.CRS_EQUAL_AREA}', always_xy := true)) / 1e4
               AS ever_burnt_ha
    FROM fires f JOIN municipalities m ON ST_Intersects(f.geometry, m.geometry)
    GROUP BY m.{key}
)"""
    return f"""
WITH main AS (  -- fires counted once, in their main unit
    SELECT {lv['main']} AS k{yr}, count(*) AS n_fires, count(*) FILTER (is_large) AS n_large
    FROM fires WHERE {lv['main']} IS NOT NULL GROUP BY ALL
),
burnt AS (  -- hectares where they burnt; fires touching the unit
    SELECT {key} AS k{yr}, count(DISTINCT fire_id) AS n_fires_touching, sum(burnt_ha) AS burnt_ha
    FROM fire_municipality GROUP BY ALL
),
spots AS (  -- hotspots of inventory fires, where they are; year = the fire's year
    SELECT m.{key} AS k{yr.replace('year', 'f.year')}, count(*) AS n_hotspots,
           count(*) FILTER (h.satellite = 'N') AS n_hotspots_snpp
    FROM hotspots h
    JOIN municipalities m ON ST_Within(h.geometry, m.geometry)
    JOIN fires f USING (fire_id)
    WHERE h.status = 'fire' AND h.in_spain
    GROUP BY ALL
),
bldg AS (  -- one row per exposed building (and year): counted once, "inside" wins
    SELECT building_id{yr}, any_value({key}) AS k, bool_or(exposure = 'inside') AS inside,
           any_value(residential) AS residential, any_value(n_dwellings) AS n_dwellings,
           any_value(condition) AS condition
    FROM buildings_exposed GROUP BY building_id{yr}
),
expo AS (
    SELECT k{yr}, count(*) AS n_buildings_exposed, count(*) FILTER (inside) AS n_inside,
           count(*) FILTER (residential = 'yes') AS n_residential_exposed,
           count(*) FILTER (residential = 'no') AS n_residential_no,
           count(*) FILTER (residential = 'unknown') AS n_residential_unknown,
           sum(n_dwellings) AS n_dwellings_exposed,  -- per building, not per pair
           count(*) FILTER (condition = 'ruin') AS n_ruin_exposed,
           count(condition) AS n_condition_known  -- only the state cadastre gives it
    FROM bldg GROUP BY ALL
),
ovt AS (  -- Overture contrast, each building once
    SELECT {key} AS k{yr}, count(DISTINCT building_id) AS n_buildings_overture
    FROM overture_exposed GROUP BY ALL
){ever},
grid AS ({grid})
SELECT g.k AS {key}, u.name AS {lv['name']}, {extra}{'g.year, ' if by_year else ''}
       coalesce(main.n_fires, 0) AS n_fires,
       coalesce(burnt.n_fires_touching, 0) AS n_fires_touching,
       coalesce(main.n_large, 0) AS n_large,
       coalesce(burnt.burnt_ha, 0) AS burnt_ha,
       100 * coalesce(burnt.burnt_ha, 0) / (100 * u.area_km2) AS pct_area_burnt,{totals}
       coalesce(spots.n_hotspots, 0) AS n_hotspots,
       coalesce(spots.n_hotspots_snpp, 0) AS n_hotspots_snpp,
       coalesce(expo.n_buildings_exposed, 0) AS n_buildings_exposed,
       coalesce(expo.n_inside, 0) AS n_inside,
       coalesce(expo.n_buildings_exposed - expo.n_inside, 0) AS n_within_100m,
       coalesce(expo.n_residential_exposed, 0) AS n_residential_exposed,
       coalesce(expo.n_residential_no, 0) AS n_residential_no,
       coalesce(expo.n_residential_unknown, 0) AS n_residential_unknown,
       100 * expo.n_residential_unknown / expo.n_buildings_exposed AS pct_residential_unknown,
       coalesce(expo.n_dwellings_exposed, 0) AS n_dwellings_exposed,
       coalesce(expo.n_ruin_exposed, 0) AS n_ruin_exposed,
       100 * expo.n_ruin_exposed / nullif(expo.n_condition_known, 0) AS pct_ruin_exposed,
       CASE WHEN {lv['overture']} THEN coalesce(ovt.n_buildings_overture, 0) END
           AS n_buildings_overture,
       u.area_km2
FROM grid g
JOIN {lv['units']} u ON u.{key} = g.k
LEFT JOIN main USING (k{yr})
LEFT JOIN burnt USING (k{yr})
LEFT JOIN spots USING (k{yr})
LEFT JOIN expo USING (k{yr})
LEFT JOIN ovt USING (k{yr}){'' if by_year else ' LEFT JOIN ever USING (k)'}
ORDER BY g.k{yr}
"""


# Hectares are measured in each fire's UTM zone and the union in EPSG:3035: the two
# measures differ slightly, so land burnt once may give ever_burnt_ha a hair above burnt_ha
EVER_BURNT_TOLERANCE = 0.001  # 0.1 % of burnt_ha
EVER_BURNT_TOLERANCE_HA = 0.5  # small municipal pieces: absolute margin as well


def check(level: str, per_year: pd.DataFrame, totals: pd.DataFrame,
          con: duckdb.DuckDBPyConnection) -> None:
    """The aggregates must add up to the tables they come from (every level the same)."""
    q = lambda sql: con.sql(sql).fetchall()[0]  # noqa: E731
    n_fires, ha = q(f"SELECT count(*) FILTER ({LEVELS[level]['main']} IS NOT NULL), "
                    "sum(area_spain_ha) FROM fires")
    n_spots = q("SELECT count(*) FROM hotspots WHERE status = 'fire' AND in_spain")[0]
    n_bldg_year, n_bldg = q("SELECT count(DISTINCT (building_id, year)), "
                            "count(DISTINCT building_id) FROM buildings_exposed")
    dwellings = q("SELECT sum(n) FROM (SELECT any_value(n_dwellings) AS n "
                  "FROM buildings_exposed GROUP BY building_id)")[0]
    expected = [
        ("n_fires", per_year, n_fires), ("n_fires", totals, n_fires),
        ("n_hotspots", per_year, n_spots), ("n_hotspots", totals, n_spots),
        ("n_buildings_exposed", per_year, n_bldg_year), ("n_buildings_exposed", totals, n_bldg),
        ("n_dwellings_exposed", totals, dwellings),
    ]
    for col, table, value in expected:
        if table[col].sum() != value:
            raise ValueError(f"{level}: {col} adds up to {table[col].sum()}, not {value}")
    for table in (per_year, totals):  # hectares: the same at every level (0.01 %)
        if abs(table["burnt_ha"].sum() - ha) > 0.01 * ha / 100:
            raise ValueError(f"{level}: burnt_ha adds up to {table['burnt_ha'].sum():.1f}, not {ha:.1f}")
        res = table[["n_residential_exposed", "n_residential_no", "n_residential_unknown"]].sum(axis=1)
        if (res != table["n_buildings_exposed"]).any():
            raise ValueError(f"{level}: yes + no + unknown must equal the exposed buildings")
    if LEVELS[level]["all_units"]:
        n_units = q(f"SELECT count(*) FROM {LEVELS[level]['units']}")[0]
        if len(per_year) != n_units * (config.YEAR_END - config.YEAR_START + 1):
            raise ValueError(f"{level}: {len(per_year)} rows, expected units x years")
    over = totals["ever_burnt_ha"] > totals["burnt_ha"] * (1 + EVER_BURNT_TOLERANCE) + EVER_BURNT_TOLERANCE_HA
    if over.any():
        raise ValueError(f"{level}: burnt at least once > burnt in total in "
                         f"{totals.loc[over, LEVELS[level]['name']].tolist()}")


def write_level(level: str, per_year: pd.DataFrame, totals: pd.DataFrame, out: Path) -> Path:
    """<level>_year.{parquet,csv} and <level>.{parquet (GeoParquet),csv}; returns the totals file."""
    per_year.to_parquet(out / f"{level}_year.parquet", index=False)
    per_year.to_csv(out / f"{level}_year.csv", index=False)
    totals["geometry"] = gpd.GeoSeries.from_wkb(totals["geometry"].apply(bytes))
    totals = gpd.GeoDataFrame(totals, geometry="geometry", crs=config.CRS_STORAGE)
    totals.attrs = {"period": f"{config.YEAR_START}-{config.YEAR_END}",
                    "rules": "fires: main unit; hectares, hotspots and exposed buildings: where "
                             "they are; each building once per unit (and year), inside wins",
                    "area_crs": config.CRS_EQUAL_AREA}
    totals.to_parquet(out / f"{level}.parquet")
    totals.drop(columns="geometry").to_csv(out / f"{level}.csv", index=False)
    return out / f"{level}.parquet"


def build_aggregates(db_file: Path = config.DATABASE_FILE,
                     out: Path = config.AGGREGATES_DIR) -> list[Path]:
    """Aggregates per community, province and municipality (per year and 2017-2025)."""
    out.mkdir(parents=True, exist_ok=True)
    files = []
    with duckdb.connect(str(db_file), read_only=True) as con:
        con.sql("LOAD spatial")
        for level in LEVELS:
            t0 = time.time()
            per_year = con.sql(aggregate_sql(level, by_year=True)).df()
            totals = con.sql(aggregate_sql(level, by_year=False)).df()
            check(level, per_year, totals, con)
            files.append(write_level(level, per_year, totals, out))
            log.info("%-12s %5d rows per year, %4d units; %d buildings exposed, %.0f ha (%.1f s)",
                     level, len(per_year), len(totals), totals["n_buildings_exposed"].sum(),
                     totals["burnt_ha"].sum(), time.time() - t0)
    return files


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_aggregates(build_database())
