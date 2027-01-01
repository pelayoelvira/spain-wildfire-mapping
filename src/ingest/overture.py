"""Extract: Overture Maps buildings around the fires of Navarre and the Basque Country.

Contrast source only (the figures come from the cadastres). Overture publishes
its buildings as GeoParquet on S3; DuckDB reads them in place and, thanks to the
`bbox` column, only the row groups that touch the area are transferred. The
release is fixed in config.py and kept in the file name and metadata. Only the last
two releases stay online; if ours is gone, the latest one is used.

Run: pixi run python -m src.ingest.overture
"""

import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import geopandas as gpd
import requests

from src import config
from src.ingest.effis import first_cut_zones

log = logging.getLogger(__name__)


def available_release() -> str:
    """The release of the project if Overture still serves it, otherwise the latest one."""
    r = requests.get(config.OVERTURE_STAC_URL, timeout=60)
    r.raise_for_status()
    catalog = r.json()
    online = [link["href"] for link in catalog["links"] if link["rel"] == "child"]
    if any(f"/{config.OVERTURE_RELEASE}/" in href for href in online):
        return config.OVERTURE_RELEASE
    log.warning("Overture release %s is no longer online, using %s: the contrast figures "
                "may change a little", config.OVERTURE_RELEASE, catalog["latest"])
    return catalog["latest"]


def extract_path(release: str) -> Path:
    """File of the extract of one release."""
    return config.OVERTURE_DIR / f"buildings_navarre_basque_{release}.parquet"


def contrast_zones(effis_file: Path) -> gpd.GeoDataFrame:
    """First-cut fire zones (perimeter + 100 m) that touch Navarre or the Basque Country."""
    zones = first_cut_zones(effis_file)
    provinces = gpd.read_parquet(config.BOUNDARIES_DIR / "province.parquet").to_crs(zones.crs)
    code = provinces["nationalCode"].astype(str).str.zfill(11).str[4:6]
    region = provinces[code.isin(config.OVERTURE_PROVINCES)].union_all()
    return zones[zones.intersects(region)].reset_index(drop=True)


def extract_overture(effis_file: Path) -> Path:
    """Overture buildings touching the contrast zones, saved as GeoParquet (EPSG:4326).

    The extract of the release of the project is reused if it is on disk.
    """
    if extract_path(config.OVERTURE_RELEASE).exists():
        log.info("Reusing the extract of release %s", config.OVERTURE_RELEASE)
        return extract_path(config.OVERTURE_RELEASE)
    release = available_release()
    zones = contrast_zones(effis_file)
    west, south, east, north = (float(x) for x in zones.total_bounds)
    log.info("Release %s, %d fire zones, bbox %.3f %.3f %.3f %.3f",
             release, len(zones), west, south, east, north)

    db = duckdb.connect()
    db.execute("INSTALL httpfs; LOAD httpfs; INSTALL spatial; LOAD spatial;")
    db.execute(f"SET s3_region = '{config.OVERTURE_S3_REGION}'")
    # The zones go to DuckDB as WKB, so the spatial filter is done in SQL
    db.register("zones_df", zones.assign(wkb=zones.geometry.to_wkb())[["fire", "wkb"]])
    db.execute("CREATE TABLE zones AS SELECT fire, ST_GeomFromWKB(wkb) AS geom FROM zones_df")

    source = config.OVERTURE_BUILDINGS_S3.format(release=release)
    t0 = time.time()
    # 1) bbox filter on Overture's own bbox column: only matching row groups are read;
    # 2) keep the buildings that intersect at least one fire zone
    df = db.execute(f"""
        WITH b AS (
            SELECT id, subtype, class, height, num_floors,
                   sources[1].dataset AS dataset, geometry
            FROM read_parquet('{source}')
            WHERE bbox.xmin <= ? AND bbox.xmax >= ? AND bbox.ymin <= ? AND bbox.ymax >= ?
        )
        SELECT id, subtype, class, height, num_floors, dataset, ST_AsWKB(geometry) AS wkb
        FROM b
        WHERE EXISTS (SELECT 1 FROM zones z WHERE ST_Intersects(b.geometry, z.geom))
        """, [east, west, north, south]).df()
    minutes = (time.time() - t0) / 60

    geometry = gpd.GeoSeries.from_wkb(df.pop("wkb").map(bytes), crs=config.CRS_STORAGE)
    buildings = gpd.GeoDataFrame(df, geometry=geometry)
    buildings.attrs.update({
        "source": source,
        "release": release,
        "stac_catalog": config.OVERTURE_STAC_URL,
        "bbox": [west, south, east, north],
        "n_fire_zones": len(zones),
        "extracted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    })
    out = extract_path(release)
    out.parent.mkdir(parents=True, exist_ok=True)
    buildings.to_parquet(out)
    log.info("%d buildings in %.1f min -> %s (%.1f MB)", len(buildings), minutes, out,
             out.stat().st_size / 1e6)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    extract_overture(config.EFFIS_SPAIN_FILE)
