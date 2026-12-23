"""DuckDB database over the harmonised GeoParquet tables + CCAA aggregates.

The database holds only views: the data stay in the GeoParquet files of
data/interim/ (and the IGN boundaries in data/raw/), and DuckDB reads them on
each query, with partition pruning on `year` and `province`.

Outputs:
- data/wildfires.duckdb: views fires, fire_municipality, fire_firms, hotspots,
  buildings, buildings_overture, ccaa, provinces, municipalities;
- data/processed/aggregates/ccaa_year.{parquet,csv}: one row per community and
  year (19 units x 9 years, zeros included);
- data/processed/aggregates/ccaa.{parquet,csv}: one row per community with the
  2017-2025 totals, incl. the land burnt at least once (GeoParquet with its
  polygon; the CSV without it).

Counting rules: a fire counts once, in its main community (most hectares);
hectares and hotspots count where they are (fire x municipality table, and the
municipality that contains each hotspot).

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
    }
    with duckdb.connect(str(db_file)) as con:
        con.sql("INSTALL spatial; LOAD spatial")
        for name, source in views.items():
            con.sql(f"CREATE VIEW {name} AS SELECT * FROM {source}")
        con.sql(f"CREATE VIEW ccaa AS SELECT * EXCLUDE (province_code, unit_code) "
                f"FROM ({boundary_view('community')}) WHERE ccaa_code <> '{UNASSIGNED_CCAA}'")
        con.sql(f"CREATE VIEW provinces AS SELECT * EXCLUDE (unit_code) "
                f"FROM ({boundary_view('province')})")
        con.sql(f"CREATE VIEW municipalities AS {boundary_view('municipality')}")
        for name in [*views, "ccaa", "provinces", "municipalities"]:
            n = con.sql(f"SELECT count(*) FROM {name}").fetchall()[0][0]
            log.info("View %-18s %10d rows", name, n)
    return db_file


CCAA_YEAR_SQL = f"""
WITH grid AS (  -- every community x every year, so that no year is missing
    SELECT c.ccaa_code, c.name AS ccaa_name, c.area_km2, y.year
    FROM ccaa c CROSS JOIN range({config.YEAR_START}, {config.YEAR_END} + 1) y(year)
),
main AS (  -- fires counted once, in their main community
    SELECT ccaa_code, year, count(*) AS n_fires, count(*) FILTER (is_large) AS n_large
    FROM fires GROUP BY ALL
),
burnt AS (  -- hectares where they burnt; fires touching the community
    SELECT ccaa_code, year, count(DISTINCT fire_id) AS n_fires_touching,
           sum(burnt_ha) AS burnt_ha
    FROM fire_municipality GROUP BY ALL
),
spots AS (  -- hotspots of inventory fires, in the community where they are;
            -- the year is the fire's year (a fire of 31 Dec can burn into January)
    SELECT m.ccaa_code, f.year, count(*) AS n_hotspots,
           count(*) FILTER (h.satellite = 'N') AS n_hotspots_snpp
    FROM hotspots h
    JOIN municipalities m ON ST_Within(h.geometry, m.geometry)
    JOIN fires f USING (fire_id)
    WHERE h.status = 'fire' AND h.in_spain
    GROUP BY ALL
)
SELECT g.ccaa_code, g.ccaa_name, g.year,
       coalesce(main.n_fires, 0) AS n_fires,
       coalesce(burnt.n_fires_touching, 0) AS n_fires_touching,
       coalesce(main.n_large, 0) AS n_large,
       coalesce(burnt.burnt_ha, 0) AS burnt_ha,
       coalesce(spots.n_hotspots, 0) AS n_hotspots,
       coalesce(spots.n_hotspots_snpp, 0) AS n_hotspots_snpp,
       g.area_km2,
       100 * coalesce(burnt.burnt_ha, 0) / (100 * g.area_km2) AS pct_area_burnt
FROM grid g
LEFT JOIN main USING (ccaa_code, year)
LEFT JOIN burnt USING (ccaa_code, year)
LEFT JOIN spots USING (ccaa_code, year)
ORDER BY g.ccaa_code, g.year
"""

# Totals 2017-2025 per community. Each fire has one year, so the yearly counts of
# fires touching a community add up to the fires touching it over the period.
# Two burnt shares, for two questions:
# - pct_area_burnt: hectares burnt each year, added up (land burnt twice counts twice);
#   the figure comparable with the official statistics (EGIF adds up yearly areas);
# - pct_area_ever_burnt: union of the perimeters (land burnt at least once), the share
#   of the territory affected. The union is cut by municipalities (small polygons:
#   3 s instead of 17 s with the communities) and measured in the equal-area CRS.
CCAA_SQL = f"""
WITH ever AS (
    SELECT m.ccaa_code,
           ST_Area(ST_Transform(ST_Union_Agg(ST_Intersection(f.geometry, m.geometry)),
                   '{config.CRS_STORAGE}', '{config.CRS_EQUAL_AREA}', always_xy := true)) / 1e4
               AS ever_burnt_ha
    FROM fires f JOIN municipalities m ON ST_Intersects(f.geometry, m.geometry)
    GROUP BY m.ccaa_code
)
SELECT t.ccaa_code, t.ccaa_name, sum(n_fires)::BIGINT AS n_fires,  -- sum() gives HUGEINT
       sum(n_fires_touching)::BIGINT AS n_fires_touching, sum(n_large)::BIGINT AS n_large,
       sum(burnt_ha) AS burnt_ha, coalesce(any_value(e.ever_burnt_ha), 0) AS ever_burnt_ha,
       sum(n_hotspots)::BIGINT AS n_hotspots,
       sum(n_hotspots_snpp)::BIGINT AS n_hotspots_snpp, any_value(t.area_km2) AS area_km2,
       100 * sum(burnt_ha) / (100 * any_value(t.area_km2)) AS pct_area_burnt,
       100 * coalesce(any_value(e.ever_burnt_ha), 0) / (100 * any_value(t.area_km2))
           AS pct_area_ever_burnt,
       ST_AsWKB(any_value(c.geometry)) AS geometry
FROM ccaa_year t JOIN ccaa c USING (ccaa_code) LEFT JOIN ever e USING (ccaa_code)
GROUP BY t.ccaa_code, t.ccaa_name ORDER BY t.ccaa_code
"""
# Hectares are measured in each fire's UTM zone and the union in EPSG:3035: the two
# measures differ slightly, so land burnt once may give ever_burnt_ha a hair above burnt_ha
EVER_BURNT_TOLERANCE = 0.001  # 0.1 % of burnt_ha


def check(ccaa_year: pd.DataFrame, con: duckdb.DuckDBPyConnection) -> None:
    """The aggregates must add up to the tables they come from."""
    fires = con.sql("SELECT count(*), sum(area_spain_ha) FROM fires").fetchall()[0]
    spots = con.sql("SELECT count(*) FROM hotspots WHERE status = 'fire' AND in_spain").fetchall()[0]
    if ccaa_year["n_fires"].sum() != fires[0]:
        raise ValueError(f"n_fires adds up to {ccaa_year['n_fires'].sum()}, not {fires[0]}")
    if abs(ccaa_year["burnt_ha"].sum() - fires[1]) > 0.01 * fires[1] / 100:  # 0.01 %
        raise ValueError(f"burnt_ha adds up to {ccaa_year['burnt_ha'].sum():.1f}, not {fires[1]:.1f}")
    if ccaa_year["n_hotspots"].sum() != spots[0]:
        raise ValueError(f"n_hotspots adds up to {ccaa_year['n_hotspots'].sum()}, not {spots[0]} "
                         "(a hotspot in no municipality or in two)")
    if len(ccaa_year) != 19 * (config.YEAR_END - config.YEAR_START + 1):
        raise ValueError(f"{len(ccaa_year)} rows, expected 19 communities x years")


def ccaa_aggregates(db_file: Path = config.DATABASE_FILE,
                    out: Path = config.AGGREGATES_DIR) -> tuple[Path, Path]:
    """Aggregates per community and year, and per community (2017-2025)."""
    out.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(db_file), read_only=True) as con:
        con.sql("LOAD spatial")
        t0 = time.time()
        ccaa_year = con.sql(CCAA_YEAR_SQL).df()
        log.info("CCAA x year aggregates: %d rows in %.1f s", len(ccaa_year), time.time() - t0)
        check(ccaa_year, con)
        con.register("ccaa_year", ccaa_year)
        totals = con.sql(CCAA_SQL).df()
    over = totals["ever_burnt_ha"] > totals["burnt_ha"] * (1 + EVER_BURNT_TOLERANCE)
    if over.any():
        raise ValueError(f"Burnt at least once > burnt in total: {totals.loc[over, 'ccaa_name'].tolist()}")
    log.info("Burnt at least once: %.0f of %.0f ha (%.1f %% burnt again)",
             totals["ever_burnt_ha"].sum(), totals["burnt_ha"].sum(),
             100 * (1 - totals["ever_burnt_ha"].sum() / totals["burnt_ha"].sum()))

    ccaa_year_file = out / "ccaa_year.parquet"
    ccaa_year.to_parquet(ccaa_year_file, index=False)
    ccaa_year.to_csv(out / "ccaa_year.csv", index=False)

    totals["geometry"] = gpd.GeoSeries.from_wkb(totals["geometry"].apply(bytes))
    totals = gpd.GeoDataFrame(totals, geometry="geometry", crs=config.CRS_STORAGE)
    totals.attrs = {"period": f"{config.YEAR_START}-{config.YEAR_END}",
                    "rules": "fires: main community; hectares and hotspots: where they are",
                    "area_crs": config.CRS_EQUAL_AREA}
    ccaa_file = out / "ccaa.parquet"
    totals.to_parquet(ccaa_file)
    totals.drop(columns="geometry").to_csv(out / "ccaa.csv", index=False)
    log.info("Saved %s and %s (+ CSV)", ccaa_year_file, ccaa_file)
    return ccaa_year_file, ccaa_file


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ccaa_aggregates(build_database())
