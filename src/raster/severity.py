"""Burn severity (dNBR) of the large fires with Sentinel-2.

For each fire: search the scenes before and after it (STAC), choose the dates with
enough valid pixels over the fire, build a median composite of each window and
subtract their NBR. Each fire is computed in its own UTM zone at 20 m.

Outputs per fire in `data/processed/severity/`:
- `<fire_id>_dnbr.tif`: dNBR of the whole bounding box (Cloud Optimized GeoTIFF);
- `<fire_id>.json`: statistics of the burnt area inside Spain, dates and collection.
A fire without usable dates only gets the JSON, with status "no_severity" and the
reason. Fires with a JSON are skipped, so an interrupted run can be resumed.

Run: python -m src.raster.severity [fire_id ...] [--force]   (no ids = all large fires)
"""

import argparse
import json
import logging
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

import geopandas as gpd
import numpy as np
import odc.stac
import pandas as pd
import pystac
import pystac_client
import rasterio
import rioxarray  # noqa: F401  (adds the .rio accessor)
import shapely
import xarray as xr
from rasterio.errors import NotGeoreferencedWarning
from rasterio.features import geometry_mask

from src import config

log = logging.getLogger(__name__)

# GDAL settings to read COGs over HTTP, with time limits (seconds) so that a stuck
# read ends in an error and the batch goes on. They are given to odc-stac because its
# own defaults (10 retries) replace the environment variables. GDAL makes about 6
# attempts per file and repeats them with each retry: one retry means about 12
# minutes at worst.
GDAL_HTTP = {"GDAL_HTTP_MULTIRANGE": "YES", "GDAL_HTTP_MAX_RETRY": "1",
             "GDAL_HTTP_RETRY_DELAY": "2", "GDAL_HTTP_CONNECTTIMEOUT": "30",
             "GDAL_HTTP_TIMEOUT": "60"}
odc.stac.configure_rio(cloud_defaults=True, **GDAL_HTTP)  # no folder listing, joined ranges
# raised inside odc-stac while reprojecting, does not affect the result
warnings.filterwarnings("ignore", category=NotGeoreferencedWarning)

NIR, SWIR2, SCL = (config.S2_BANDS[b] for b in ("nir", "swir2", "scl"))
SNOW_CLASS = 11
CHUNKS = {"x": 512, "y": 512}
STAC_TIMEOUT_S = 60


def load_large_fires() -> gpd.GeoDataFrame:
    """Large fires (> 500 ha) with the start and end dates that place the windows."""
    fires = gpd.read_parquet(config.FIRES_DIR)
    firms = pd.read_parquet(config.FIRE_FIRMS_FILE,
                            columns=["fire_id", "first_detection_utc", "last_detection_utc"])
    fires = fires[fires["is_large"]].merge(firms, on="fire_id", validate="1:1")
    # min/max skip missing values: a fire without hotspots keeps its EFFIS dates
    fires["window_start"] = fires[["start_date", "first_detection_utc"]].min(axis=1)
    fires["window_end"] = fires[["end_date", "last_detection_utc"]].max(axis=1)
    return fires.set_index("fire_id")


def windows(fire: pd.Series) -> dict[str, tuple[date, date]]:
    """First and last day of the pre-fire and post-fire windows."""
    def days(anchor: pd.Timestamp, offsets: tuple[int, int]) -> tuple[date, date]:
        return tuple((anchor + pd.Timedelta(days=d)).date() for d in offsets)

    return {"pre": days(fire["window_start"], config.PRE_FIRE_WINDOW_DAYS),
            "post": days(fire["window_end"], config.POST_FIRE_WINDOW_DAYS)}


def search_items(collection: str, bbox: tuple, window: tuple[date, date]) -> list[pystac.Item]:
    """Scenes of one window with public files, without the almost fully clouded tiles.

    A few scenes (8 of 11,565) link to a bucket that needs credentials (`s3://`): GDAL
    hangs on them. All of them have a public copy of the same tile and day.
    """
    catalog = pystac_client.Client.open(config.STAC_URL, timeout=STAC_TIMEOUT_S)
    search = catalog.search(collections=[collection], bbox=bbox,
                            datetime=f"{window[0]}/{window[1]}",
                            query={"eo:cloud_cover": {"lt": config.MAX_CLOUD_COVER}})
    return [item for item in search.items()
            if all(item.assets[b].href.startswith("https://") for b in (SCL, NIR, SWIR2))]


def load_scl(items: list[pystac.Item], bbox: tuple, epsg: int) -> xr.DataArray:
    """Scene classes of every date over the fire (classes: nearest, never averaged)."""
    ds = odc.stac.load(items, bands=[SCL], bbox=bbox, crs=epsg,
                       resolution=config.S2_RESOLUTION_M, chunks=CHUNKS,
                       groupby="solar_day", resampling="nearest")
    return ds[SCL].compute()


def date_table(scl: xr.DataArray) -> pd.DataFrame:
    """Share of valid and snow pixels in the bbox per date, and whether the date is used."""
    table = pd.DataFrame({
        "date": [pd.Timestamp(t).date() for t in scl.time.values],
        "valid": scl.isin(config.SCL_VALID_CLASSES).mean(["x", "y"]).values.round(3),
        "snow": (scl == SNOW_CLASS).mean(["x", "y"]).values.round(3),
    })
    table["usable"] = table["valid"] >= config.MIN_VALID_FRACTION
    return table


def scale_offset(item: pystac.Item, band: str) -> tuple[float, float]:
    """Scale and offset that turn the digital numbers of a band into reflectance.

    Recent scenes give an offset of -0.1 that must be applied only once. In
    `sentinel-2-l2a`, `boa_offset_applied` says whether Earth Search has already applied
    it to the pixels, but from 2022-02-28 on some scenes say "no" by mistake: from that
    date the offset is always taken as applied (checked for every year, 2022-2025).
    """
    raster = item.assets[band].extra_fields["raster:bands"][0]
    applied = item.properties.get("earthsearch:boa_offset_applied", False) or (
        item.collection_id == "sentinel-2-l2a"
        and item.datetime.date() >= config.S2_OFFSET_APPLIED_FROM)
    return raster["scale"], 0.0 if applied else raster["offset"]


def reflectance_problem(item: pystac.Item) -> str | None:
    """Reason why the reflectance of a scene looks impossible, or None.

    Reads a reduced copy of the whole SWIR2 tile, where there are always dark pixels:
    many negative values mean that the offset was subtracted twice, and a high minimum
    that it was not subtracted.
    """
    scale, offset = scale_offset(item, SWIR2)
    try:
        with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", **GDAL_HTTP), \
                rasterio.open(item.assets[SWIR2].href) as src:
            pixels = src.read(1, out_shape=(src.height // 8, src.width // 8))
    except rasterio.errors.RasterioError as error:
        return f"not checked ({error})"
    reflectance = pixels[pixels > 0] * scale + offset
    if reflectance.size == 0:
        return None
    negative, minimum = float((reflectance < 0).mean()), float(reflectance.min())
    if negative > config.MAX_NEGATIVE_FRACTION:
        return f"{100 * negative:.1f} % negative reflectance: offset subtracted twice?"
    if minimum > config.MAX_DARKEST_REFLECTANCE:
        return f"minimum reflectance {minimum:.3f}: offset not subtracted?"
    return None


def check_reflectance(items: list[pystac.Item]) -> dict[str, str]:
    """Log the scenes with impossible reflectance; it never stops the run."""
    with ThreadPoolExecutor(8) as pool:
        reasons = pool.map(reflectance_problem, items)
        problems = {item.id: why for item, why in zip(items, reasons) if why}
    for scene, why in problems.items():
        log.warning("CHECK %s: %s", scene, why)
    return problems


def daily_scale_offset(items: list[pystac.Item], band: str) -> dict[date, tuple[float, float]]:
    """Scale and offset per date; error if the scenes merged in one day do not agree."""
    values: dict[date, set] = {}
    for item in items:
        values.setdefault(item.datetime.date(), set()).add(scale_offset(item, band))
    mixed = {str(day): v for day, v in values.items() if len(v) > 1}
    if mixed:
        raise ValueError(f"Different scale/offset in one day for {band}: {mixed}")
    return {day: v.pop() for day, v in values.items()}


def median_nbr(items: list[pystac.Item], scl: xr.DataArray, usable: list[date]) -> xr.DataArray:
    """NBR of the median composite of the usable dates, on the grid of the SCL."""
    items = [i for i in items if i.datetime.date() in usable]
    ds = odc.stac.load(items, bands=[NIR, SWIR2], geobox=scl.odc.geobox, chunks=CHUNKS,
                       groupby="solar_day", resampling="nearest")
    days = [pd.Timestamp(t).date() for t in ds.time.values]
    scl = scl.isel(time=[pd.Timestamp(t).date() in usable for t in scl.time.values])
    valid = scl.isin(config.SCL_VALID_CLASSES).values  # same dates, same order
    if days != [pd.Timestamp(t).date() for t in scl.time.values]:
        raise ValueError("SCL and reflectance bands do not have the same dates")

    composite = {}
    for band in (NIR, SWIR2):
        per_day = daily_scale_offset(items, band)
        scale, offset = (xr.DataArray(np.float32([per_day[d][k] for d in days]), dims="time")
                         for k in (0, 1))
        reflectance = ds[band].where((ds[band] > 0) & valid).astype("float32") * scale + offset
        composite[band] = reflectance.clip(min=0).chunk({"time": -1}).median("time")
    nir, swir2 = composite[NIR], composite[SWIR2]
    return ((nir - swir2) / (nir + swir2)).compute()


def burnt_mask(fire: pd.Series, geobox) -> np.ndarray:
    """Pixels whose centre is burnt land inside Spain."""
    country = gpd.read_parquet(config.BOUNDARIES_DIR / "country.parquet")
    near = country.geometry.clip_by_rect(*shapely.box(*fire["geometry"].bounds).buffer(0.1).bounds)
    in_spain = gpd.GeoSeries([fire["geometry"]], crs=config.CRS_STORAGE).intersection(
        near.to_crs(config.CRS_STORAGE).union_all())
    shape = in_spain.to_crs(int(fire["utm_epsg"])).iloc[0]
    return geometry_mask([shape], out_shape=geobox.shape, transform=geobox.transform, invert=True)


def severity_stats(nbr: dict[str, xr.DataArray], dnbr: xr.DataArray, burnt: np.ndarray) -> dict:
    """Mean dNBR and share of each severity class over the burnt pixels with data.

    `pct_no_valid_obs` is the share of the burnt area without any valid observation
    before or after the fire (no dNBR there): it tells how far the figures of a fire
    can be trusted. The classes are shares of the rest, so they add up to 100.
    """
    def pct_missing(raster: xr.DataArray) -> float:
        return round(100 * float(np.isnan(raster.values[burnt]).mean()), 2) if burnt.any() else 100.0

    values = dnbr.values[burnt]
    data = values[np.isfinite(values)]
    stats = {"n_pixels": int(burnt.sum()),
             "pct_no_valid_obs": pct_missing(dnbr),
             "pct_no_valid_obs_pre": pct_missing(nbr["pre"]),
             "pct_no_valid_obs_post": pct_missing(nbr["post"])}
    if data.size:
        counts = np.bincount(np.digitize(data, config.DNBR_BINS),
                             minlength=len(config.DNBR_CLASS_NAMES))
        stats["dnbr_mean"] = round(float(data.mean()), 4)
        for name, n in zip(config.DNBR_CLASS_NAMES, counts):
            stats[f"pct_{name.replace('-', '_')}"] = round(100 * n / data.size, 2)
    return stats


def compute_fire(fire: pd.Series, collection: str = config.SEVERITY_COLLECTION
                 ) -> tuple[dict, xr.DataArray | None]:
    """dNBR of one fire; (record, None) if a window has no usable date."""
    bbox, epsg = fire["geometry"].bounds, int(fire["utm_epsg"])
    record = {"collection": collection, "windows": {}, "seconds": {}}
    items, scl, usable, missing = {}, {}, {}, []
    for name, window in windows(fire).items():
        t0 = time.time()
        items[name] = search_items(collection, bbox, window)
        t1 = time.time()
        table = pd.DataFrame(columns=["date", "valid", "snow", "usable"])
        if items[name]:
            scl[name] = load_scl(items[name], bbox, epsg)
            table = date_table(scl[name])
        usable[name] = table.loc[table["usable"].astype(bool), "date"].tolist()
        record["windows"][name] = {"from": window[0], "to": window[1],
                                   "n_dates": len(table), "n_usable": len(usable[name]),
                                   "dates": table.to_dict("records")}
        record["seconds"][f"search_{name}"] = round(t1 - t0, 1)
        record["seconds"][f"scl_{name}"] = round(time.time() - t1, 1)
        if not usable[name]:
            missing.append(f"no usable dates {name}-fire ({len(table)} candidates)")
    if missing:
        return record | {"status": "no_severity", "reason": "; ".join(missing)}, None

    used = [i for name in items for i in items[name] if i.datetime.date() in usable[name]]
    t0 = time.time()
    record["reflectance_warnings"] = check_reflectance(used)
    record["seconds"]["check"] = round(time.time() - t0, 1)

    t0 = time.time()
    nbr = {name: median_nbr(items[name], scl[name], usable[name]) for name in items}
    dnbr = (nbr["pre"] - nbr["post"]).astype("float32")
    record["seconds"]["bands"] = round(time.time() - t0, 1)
    for name in items:
        record["windows"][name]["scenes"] = sorted(
            i.id for i in items[name] if i.datetime.date() in usable[name])
    record |= severity_stats(nbr, dnbr, burnt_mask(fire, dnbr.odc.geobox))
    if "dnbr_mean" not in record:
        return record | {"status": "no_severity", "reason": "no valid pixels in the burnt area"}, None
    return record | {"status": "ok"}, dnbr


def write_cog(dnbr: xr.DataArray, path: Path, epsg: int) -> None:
    """Write the dNBR as a Cloud Optimized GeoTIFF (tiled, with overviews, deflate)."""
    dnbr = dnbr.rename("dnbr").rio.write_crs(epsg).rio.write_nodata(np.nan)
    part = path.with_suffix(".part.tif")  # renamed when complete: no half-written raster
    dnbr.rio.to_raster(part, driver="COG", compress="deflate")
    part.rename(path)


def fire_severity(fire_id: str, fires: gpd.GeoDataFrame | None = None) -> Path:
    """Compute one fire and save its raster and statistics; returns the JSON path."""
    fire = (load_large_fires() if fires is None else fires).loc[fire_id]
    config.SEVERITY_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    record, dnbr = compute_fire(fire)
    if dnbr is None:
        log.info("%s: %s", fire_id, record["reason"])
    else:
        write_cog(dnbr, config.SEVERITY_DIR / f"{fire_id}_dnbr.tif", int(fire["utm_epsg"]))
    record = {"fire_id": fire_id, "utm_epsg": int(fire["utm_epsg"])} | record
    record["seconds"]["total"] = round(time.time() - t0, 1)
    out = config.SEVERITY_DIR / f"{fire_id}.json"
    out.write_text(json.dumps(record, indent=1, default=str))  # last: marks the fire as done
    log.info("%s: %s, %s s", fire_id, record["status"], record["seconds"]["total"])
    return out


def run_severity(fire_ids: list[str] | None = None, force: bool = False) -> Path:
    """Compute several fires; a fire that fails is logged and the rest go on."""
    fires = load_large_fires()
    failed = []
    for fire_id in fire_ids or fires.index:
        if not force and (config.SEVERITY_DIR / f"{fire_id}.json").exists():
            continue
        try:
            fire_severity(fire_id, fires)
        except Exception:  # network or data error: no JSON, so the next run tries again
            log.exception("%s: failed", fire_id)
            failed.append(fire_id)
    log.info("Finished: %d failed %s", len(failed), failed)
    return config.SEVERITY_DIR


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("rasterio").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("fire_ids", nargs="*")
    parser.add_argument("--force", action="store_true", help="compute again fires already done")
    args = parser.parse_args()
    run_severity(args.fire_ids, args.force)
