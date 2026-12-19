"""Extract: EFFIS burnt area perimeters.

Downloads the full European archive and keeps the perimeters that fall in one
or more bounding boxes (Spain: mainland and Canaries), without transforming
them (all original fields, EPSG:4326, all years).

Run: pixi run python -m src.ingest.effis
"""

import logging
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio

from src import config
from src.geo import area_ha, buffer_m, utm_epsg
from src.ingest.common import download_file, file_date

log = logging.getLogger(__name__)

BBox = tuple[float, float, float, float]  # lon_min, lat_min, lon_max, lat_max


def download_effis(force: bool = False) -> Path:
    """Download the EFFIS archive (~263 MB) and return the path of the zip."""
    return download_file(config.EFFIS_URL, config.EFFIS_ZIP, force=force)


def extract_effis_bbox(zip_path: Path, boxes: dict[str, BBox], out: Path) -> Path:
    """Keep the perimeters inside the given boxes and save them as GeoParquet.

    `boxes` maps a name to a box in EPSG:4326. A perimeter is kept if it
    touches any box. Returns the path of the GeoParquet file.
    """
    # GDAL reads the shapefile inside the zip, no need to extract it
    shp = f"/vsizip/{zip_path}/{config.EFFIS_SHP_IN_ZIP}"

    # The bbox filter is in EPSG:4326: check the layer uses the same CRS first
    info = pyogrio.read_info(shp)
    if info["crs"] != config.CRS_STORAGE:
        raise ValueError(f"EFFIS CRS is {info['crs']}, expected {config.CRS_STORAGE}")
    log.info("EFFIS layer: %s, %d perimeters in Europe", info["crs"], info["features"])

    parts = []
    for name, bbox in boxes.items():
        part = pyogrio.read_dataframe(shp, bbox=bbox)
        log.info("Box %s %s: %d perimeters", name, bbox, len(part))
        parts.append(part)
    fires = pd.concat(parts, ignore_index=True)
    if fires.empty:
        raise ValueError(f"No EFFIS perimeters in the boxes {list(boxes)}")

    # A perimeter touching two boxes would be read twice: keep it once
    n_dup = fires["id"].duplicated().sum()
    if n_dup:
        log.warning("%d perimeters were in more than one box, kept once", n_dup)
        fires = fires.drop_duplicates("id", ignore_index=True)

    # Provenance stored in the GeoParquet metadata (pandas attrs are kept on read)
    downloaded_at = file_date(zip_path)
    fires.attrs.update({
        "source_url": config.EFFIS_URL,
        "source_downloaded_at": downloaded_at,
        "bboxes": {name: list(bbox) for name, bbox in boxes.items()},
    })

    out.parent.mkdir(parents=True, exist_ok=True)
    fires.to_parquet(out)
    log.info("Saved %d perimeters to %s (%.1f MB, source downloaded %s)",
             len(fires), out, out.stat().st_size / 1e6, downloaded_at)
    return out


def first_cut_zones(effis_file: Path) -> gpd.GeoDataFrame:
    """Fires of the first cut, each with its 100 m strip, in EPSG:4326.

    First cut = EFFIS perimeters of 2017-2025 larger than 30 ha (whole
    perimeter, measured in its own UTM zone) that touch Spain. It is wider than
    the inventory of Phase 3 (no 6.25 ha filter), so the downloads that depend on
    it (Cadastre, Overture) do not depend on the finer criteria.
    Columns: fire (EFFIS id), area_ha, utm_epsg, geometry (perimeter + 100 m).
    """
    fires = gpd.read_parquet(effis_file)
    year = pd.to_datetime(fires["FIREDATE"], format="mixed").dt.year
    fires = fires[year.between(config.YEAR_START, config.YEAR_END)].copy()
    epsg = utm_epsg(fires)
    fires["area_ha"] = area_ha(fires, epsg)
    fires["utm_epsg"] = epsg
    fires = fires[fires["area_ha"] > config.MIN_FIRE_AREA_HA]

    spain = gpd.read_parquet(config.BOUNDARIES_DIR / "country.parquet").to_crs(fires.crs)
    fires = fires[fires.intersects(spain.geometry.iloc[0])]
    zones = buffer_m(fires, config.EXPOSURE_BUFFER_M, fires["utm_epsg"])
    return gpd.GeoDataFrame({"fire": fires["id"], "area_ha": fires["area_ha"],
                             "utm_epsg": fires["utm_epsg"]}, geometry=zones).reset_index(drop=True)


def extract_effis_spain(zip_path: Path) -> Path:
    """Perimeters in the boxes of Spain (mainland + Canaries)."""
    return extract_effis_bbox(zip_path, config.SPAIN_BBOXES, config.EFFIS_SPAIN_FILE)


def extract_effis_asturias(zip_path: Path) -> Path:
    """Pilot: perimeters in the Asturias box."""
    return extract_effis_bbox(zip_path, {"asturias": config.ASTURIAS_BBOX},
                              config.EFFIS_ASTURIAS_FILE)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    extract_effis_spain(download_effis())
