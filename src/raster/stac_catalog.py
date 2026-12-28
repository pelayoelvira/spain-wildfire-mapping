"""Phase 4.3: static STAC catalog of the severity rasters.

Describes the dNBR rasters with the same standard used to search Sentinel-2: one
collection with one item per large fire. It is static: JSON files linked to each
other, without a server, so it can be browsed but not searched.

Each item has the EFFIS perimeter, the fire dates, the CRS and grid of the raster, the
main figures and two assets: the dNBR (Cloud Optimized GeoTIFF) and the statistics
(JSON, with the source scenes). Fires with reliability "none" have no item. The paths
are relative: the catalog keeps working if the whole severity folder is moved.

Output: data/processed/severity/stac/catalog.json
Run: python -m src.raster.stac_catalog
"""

import logging
import shutil
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pystac
import rasterio
import shapely
from pystac.extensions.projection import ProjectionExtension

from src import config

log = logging.getLogger(__name__)

FIRE_COLUMNS = ["fire_id", "start_date", "end_date", "main_municipality", "ccaa_name",
                "area_total_ha", "area_spain_ha", "utm_epsg", "geometry"]


def load_fires() -> gpd.GeoDataFrame:
    """Large fires with severity figures: perimeter, dates and statistics."""
    severity = pd.read_parquet(config.FIRE_SEVERITY_FILE)
    fires = gpd.read_parquet(config.FIRES_DIR, columns=FIRE_COLUMNS)
    return fires.merge(severity[severity["reliability"] != "none"], on="fire_id", validate="1:1")


def fire_item(fire: pd.Series) -> pystac.Item:
    """STAC item of one fire, with its raster and its statistics as assets."""
    start, end = fire["start_date"].to_pydatetime(), fire["end_date"].to_pydatetime()
    item = pystac.Item(
        id=fire["fire_id"],
        geometry=shapely.geometry.mapping(fire["geometry"]),
        bbox=list(fire["geometry"].bounds),
        datetime=start, start_datetime=start, end_datetime=end,
        properties={
            "title": f"Burn severity (dNBR), {fire['main_municipality']}, {start:%Y-%m-%d}",
            "fire:municipality": fire["main_municipality"],
            "fire:community": fire["ccaa_name"],
            "fire:area_total_ha": round(fire["area_total_ha"], 1),
            "fire:area_spain_ha": round(fire["area_spain_ha"], 1),
            "severity:dnbr_mean": round(fire["dnbr_mean"], 4),
            "severity:reliability": fire["reliability"],
            "severity:reliability_reason": fire["reliability_reason"],
        })
    raster = config.SEVERITY_DIR / f"{fire['fire_id']}_dnbr.tif"
    item.add_asset("dnbr", pystac.Asset(
        str(raster), title="dNBR, 20 m", media_type=pystac.MediaType.COG, roles=["data"]))
    item.add_asset("statistics", pystac.Asset(
        str(config.SEVERITY_DIR / f"{fire['fire_id']}.json"),
        title="Statistics, dates and source scenes",
        media_type=pystac.MediaType.JSON, roles=["metadata"]))
    with rasterio.open(raster) as src:
        if src.crs.to_epsg() != fire["utm_epsg"]:
            raise ValueError(f"{fire['fire_id']}: the raster is not in the CRS of the fire")
        ProjectionExtension.ext(item, add_if_missing=True).apply(
            epsg=src.crs.to_epsg(), shape=list(src.shape), transform=list(src.transform)[:6],
            bbox=list(src.bounds))
    return item


def check(catalog_file: Path, fires: gpd.GeoDataFrame) -> None:
    """Read the catalog from disk, validate it and open its assets; stop on any error."""
    catalog = pystac.Catalog.from_file(catalog_file)
    n_valid = catalog.validate_all()  # catalog, collection and items, official schemas
    items = {item.id: item for item in catalog.get_items(recursive=True)}
    if set(items) != set(fires["fire_id"]) or n_valid != len(items):
        raise ValueError(f"{len(items)} items ({n_valid} valid), {len(fires)} fires expected")
    for item in items.values():
        for asset in item.assets.values():
            if Path(asset.href).is_absolute() or not Path(asset.get_absolute_href()).exists():
                raise ValueError(f"{item.id}: wrong path {asset.href}")


def build_catalog() -> Path:
    """Write the catalog of the fires with severity; returns the path of catalog.json."""
    fires = load_fires()
    catalog = pystac.Catalog(
        id="spain-wildfire-mapping",
        description="Results of the project on wildfires in Spain, 2017-2025.")
    collection = pystac.Collection(
        id=config.STAC_RESULTS_COLLECTION,
        title="Burn severity (dNBR) of large wildfires in Spain, 2017-2025",
        description="dNBR at 20 m of the fires larger than 500 ha, from median composites of "
                    "Sentinel-2 L2A before and after each fire. Each raster covers the bounding "
                    "box of the fire in its own UTM zone. Contains modified Copernicus Sentinel "
                    "data; perimeters from EFFIS, European Union.",
        extent=pystac.Extent(  # recalculated from the items below
            pystac.SpatialExtent([[-180, -90, 180, 90]]), pystac.TemporalExtent([[None, None]])),
        license="other")
    catalog.add_child(collection)
    collection.add_items(fire_item(fire) for _, fire in fires.iterrows())
    collection.update_extent_from_items()

    shutil.rmtree(config.STAC_DIR, ignore_errors=True)  # no items left from an earlier run
    catalog.normalize_hrefs(str(config.STAC_DIR))
    catalog.make_all_asset_hrefs_relative()
    catalog.save(catalog_type=pystac.CatalogType.SELF_CONTAINED)

    catalog_file = config.STAC_DIR / "catalog.json"
    check(catalog_file, fires)
    log.info("%s: %d items, valid", catalog_file.relative_to(config.ROOT_DIR), len(fires))
    return catalog_file


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_catalog()
