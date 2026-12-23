"""Phase 3.2: harmonise the FIRMS hotspots and match them to the EFFIS perimeters.

Inputs: raw FIRMS hotspots (Phase 2B), raw EFFIS extract and the fires table (3.1).
Outputs, in data/interim/ (the fires table itself is not modified):
- hotspots/year=YYYY/hotspots.parquet: hotspots in Spain, plus those abroad that
  belong to a fire of the inventory, each with its matched perimeter (if any);
- fire_firms.parquet: FIRMS summary per fire (one row for each of the 2,705 fires).

Matching rule (spatio-temporal join): a hotspot belongs to the nearest EFFIS
perimeter at <= 375 m whose dates, from 1 day before the start to 5 days after
the end, include the UTC day of the hotspot. Candidates are perimeters of any
size, year and country. Ambiguous: the two nearest differ by < 187.5 m.

Run: pixi run python -m src.transform.hotspots
"""

import logging
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src import config
from src.geo import buffer_m, utm_epsg, valid_polygons
from src.transform.fires import clean_effis

log = logging.getLogger(__name__)

# FIRMS column -> name in the common model (units in the name)
RENAME = {"frp": "frp_mw", "bright_ti4": "bright_ti4_k", "bright_ti5": "bright_ti5_k",
          "type": "firms_type"}
HOTSPOT_COLUMNS = [
    "hotspot_id", "detected_at", "latitude", "longitude", "satellite", "instrument",
    "product", "version", "confidence", "frp_mw", "bright_ti4_k", "bright_ti5_k",
    "scan", "track", "daynight", "firms_type", "in_spain",
    "status", "effis_id", "fire_id", "distance_m", "n_candidates", "ambiguous", "geometry",
]
# Candidate search a little wider than the rule: the 375 m buffer is computed in
# UTM and stored in lon/lat, where its edges are slightly approximated. The exact
# 375 m test is done afterwards on the distance measured in UTM.
SEARCH_MARGIN_M = 25


def clean_hotspots(hotspots_dir: Path, boundaries_dir: Path) -> gpd.GeoDataFrame:
    """Raw hotspots without static sources, with a UTC timestamp, an id and `in_spain`."""
    raw = gpd.read_parquet(hotspots_dir)
    static = raw["firms_type" if "firms_type" in raw else "type"] == config.FIRMS_STATIC_TYPE
    h = raw[~static].drop(columns=["year", "box"], errors="ignore").rename(columns=RENAME)
    log.info("Hotspots: %d raw, %d static sources (type %d) dropped, %d kept",
             len(raw), static.sum(), config.FIRMS_STATIC_TYPE, len(h))
    # acq_time is HHMM in UTC without leading zeros: 201 = 02:01
    hhmm = h["acq_time"].astype(int).astype(str).str.zfill(4)
    h["detected_at"] = pd.to_datetime(h["acq_date"] + hhmm, format="%Y-%m-%d%H%M", utc=True)
    h["hotspot_id"] = (h["satellite"] + "_" + h["detected_at"].dt.strftime("%Y%m%dT%H%M")
                       + "_" + h["latitude"].map("{:.5f}".format)
                       + "_" + h["longitude"].map("{:.5f}".format))
    if h["hotspot_id"].duplicated().any():
        raise ValueError("Duplicated hotspot ids")

    country = gpd.read_parquet(boundaries_dir / "country.parquet")
    spain = valid_polygons(country.geometry).to_crs(config.CRS_STORAGE).iloc[0]
    shapely.prepare(spain)  # detailed outline: prepared, so the point test is fast
    h["in_spain"] = shapely.contains_xy(spain, h["longitude"], h["latitude"])
    return h.reset_index(drop=True)


def candidate_pairs(h: gpd.GeoDataFrame, perimeters: gpd.GeoDataFrame) -> pd.DataFrame:
    """Every hotspot-perimeter pair closer than 375 m, with distance and day offset.

    The distance is measured in the UTM zone of the perimeter (0 if inside).
    day_offset = 0 inside the dates of the perimeter, negative before the start
    day, positive after the end day (UTC days).
    """
    zones = perimeters[["effis_id", "start_date", "end_date", "utm_epsg"]].set_geometry(
        buffer_m(perimeters, config.MATCH_MAX_DISTANCE_M + SEARCH_MARGIN_M,
                 perimeters["utm_epsg"]))
    pairs = gpd.sjoin(h[["detected_at", "geometry"]], zones, predicate="intersects")
    pairs = pairs.rename_axis("hotspot").reset_index().drop(columns="index_right")

    # Each perimeter is reprojected once to its zone; the pairs then point to it
    # (reprojecting one copy per pair would repeat big polygons thousands of times)
    log.info("%d candidate pairs within %d m", len(pairs),
             config.MATCH_MAX_DISTANCE_M + SEARCH_MARGIN_M)
    pairs["distance_m"] = np.nan
    for epsg, idx in pairs.groupby("utm_epsg").groups.items():
        ids = pairs.loc[idx, "effis_id"]
        polys = perimeters[perimeters["effis_id"].isin(ids.unique())]
        polys = polys.set_index("effis_id").geometry.to_crs(int(epsg))
        points = gpd.GeoSeries(pairs.loc[idx, "geometry"].values,
                               crs=config.CRS_STORAGE).to_crs(int(epsg))
        pairs.loc[idx, "distance_m"] = shapely.distance(points.values,
                                                        polys.loc[ids].values)
    pairs = pairs[pairs["distance_m"] <= config.MATCH_MAX_DISTANCE_M]

    day = pairs["detected_at"].dt.normalize()
    before = (day - pairs["start_date"].dt.normalize()).dt.days.clip(upper=0)
    after = (day - pairs["end_date"].dt.normalize()).dt.days.clip(lower=0)
    pairs["day_offset"] = before + after
    return pd.DataFrame(pairs.drop(columns="geometry"))


def match(h: gpd.GeoDataFrame, pairs: pd.DataFrame, fire_ids: pd.Series) -> gpd.GeoDataFrame:
    """Assign each hotspot to its nearest perimeter among those inside the date window."""
    ok = pairs["day_offset"].between(-config.MATCH_DAYS_BEFORE, config.MATCH_DAYS_AFTER)
    c = pairs[ok].sort_values(["hotspot", "distance_m", "effis_id"])
    best = c.drop_duplicates("hotspot").set_index("hotspot")
    best["n_candidates"] = c.groupby("hotspot").size()
    second = c.groupby("hotspot")["distance_m"].nth(1)
    second.index = c.loc[second.index, "hotspot"]
    gap = second - best["distance_m"]  # NaN with a single candidate
    best["ambiguous"] = gap.reindex(best.index) < config.AMBIGUOUS_GAP_M

    h = h.join(best[["effis_id", "distance_m", "n_candidates", "ambiguous"]])
    h["n_candidates"] = h["n_candidates"].fillna(0).astype(int)
    h["ambiguous"] = h["ambiguous"].astype("boolean").fillna(False).astype(bool)
    h["fire_id"] = h["effis_id"].map(fire_ids)  # only perimeters of the inventory
    h["status"] = np.select([h["fire_id"].notna(), h["effis_id"].notna()],
                            ["fire", "other_perimeter"], "no_fire")
    return h


def fire_summary(h: gpd.GeoDataFrame, pairs: pd.DataFrame, fires: pd.DataFrame) -> pd.DataFrame:
    """FIRMS figures per fire of the inventory (one row per fire, also with 0 hotspots).

    Durations are *detection* durations: the time between the first and the last
    satellite pass that saw the fire (gross) or between the 5th and 95th
    percentiles of the detection times (robust). They are limited by the passes
    (0 h = seen in one pass) and are not the real duration of the fire.
    """
    m = h[h["status"] == "fire"]
    # Hours since the first detection of each fire, as numbers, so that percentiles
    # can be taken (small numbers: no rounding error, robust <= gross)
    first = m.groupby("fire_id")["detected_at"].transform("min")
    hours = (m["detected_at"] - first).dt.total_seconds() / 3600
    g = m.assign(t=hours, snpp=m["satellite"] == "N").groupby("fire_id")
    lo, hi = config.DETECTION_DURATION_PERCENTILES
    s = pd.DataFrame({
        "n_hotspots": g.size(),
        "n_hotspots_snpp": g["snpp"].sum(),  # one satellite in every year: comparable
        "n_hotspots_ambiguous": g["ambiguous"].sum(),
        "first_detection_utc": g["detected_at"].min(),
        "last_detection_utc": g["detected_at"].max(),
        "max_frp_mw": g["frp_mw"].max(),
        "detection_duration_robust_h": g["t"].quantile(hi / 100) - g["t"].quantile(lo / 100),
    })
    s["detection_duration_h"] = (s["last_detection_utc"] - s["first_detection_utc"]).dt.total_seconds() / 3600

    # Hotspots at <= 375 m of the fire but out of its dates and of any other fire:
    # flags perimeters that EFFIS may have dated wrong (e.g. 277955, 10 days late)
    unmatched = set(h.index[h["status"] == "no_fire"])
    out = pairs[pairs["hotspot"].isin(unmatched)].drop_duplicates(["hotspot", "effis_id"])
    out_counts = out.groupby("effis_id").size()

    s = fires[["fire_id", "effis_id"]].merge(s, left_on="fire_id", right_index=True, how="left")
    s["n_out_of_dates"] = s["effis_id"].map(out_counts).fillna(0).astype(int)
    for col in ["n_hotspots", "n_hotspots_snpp", "n_hotspots_ambiguous"]:
        s[col] = s[col].fillna(0).astype(int)
    cols = ["fire_id", "n_hotspots", "n_hotspots_snpp", "n_hotspots_ambiguous",
            "first_detection_utc", "last_detection_utc", "detection_duration_h", "detection_duration_robust_h",
            "max_frp_mw", "n_out_of_dates"]
    return s[cols]


def build_hotspots(hotspots_dir: Path = config.FIRMS_HOTSPOTS_DIR,
                   effis_file: Path = config.EFFIS_SPAIN_FILE,
                   fires_dir: Path = config.FIRES_DIR,
                   boundaries_dir: Path = config.BOUNDARIES_DIR) -> tuple[Path, Path]:
    """Build the hotspots table and the FIRMS summary per fire. Returns both paths."""
    h = clean_hotspots(hotspots_dir, boundaries_dir)
    perimeters = clean_effis(effis_file)  # all sizes, years and countries: candidates
    perimeters["utm_epsg"] = utm_epsg(perimeters)
    fires = pd.read_parquet(fires_dir, columns=["fire_id", "effis_id"])
    fire_ids = fires.set_index("effis_id")["fire_id"]

    pairs = candidate_pairs(h, perimeters)
    h = match(h, pairs, fire_ids)
    summary = fire_summary(h, pairs, fires)

    # Kept: hotspots in Spain, and those abroad that belong to a fire of the
    # inventory (a cross-border fire is one event, as its full perimeter)
    keep = h["in_spain"] | (h["status"] == "fire")
    log.info("Matching: %s; ambiguous %d", h["status"].value_counts().to_dict(),
             h["ambiguous"].sum())
    log.info("Kept %d hotspots (%d in Spain, %d abroad in inventory fires)", keep.sum(),
             h["in_spain"].sum(), (keep & ~h["in_spain"]).sum())
    h = h[keep][HOTSPOT_COLUMNS]
    h.attrs = {"source": "data/raw/firms/hotspots (FIRMS VIIRS 375 m, SP)",
               "rule": {"max_distance_m": config.MATCH_MAX_DISTANCE_M,
                        "days_before": config.MATCH_DAYS_BEFORE,
                        "days_after": config.MATCH_DAYS_AFTER,
                        "ambiguous_gap_m": config.AMBIGUOUS_GAP_M,
                        "dropped_firms_type": config.FIRMS_STATIC_TYPE}}
    check(h, summary, fires)
    return write_hotspots(h), write_summary(summary)


def check(h: gpd.GeoDataFrame, summary: pd.DataFrame, fires: pd.DataFrame) -> None:
    """Consistency checks of the two tables; raise on any failure."""
    if h["hotspot_id"].duplicated().any():
        raise ValueError("Duplicated hotspot_id")
    if len(summary) != len(fires) or summary["fire_id"].duplicated().any():
        raise ValueError("The FIRMS summary must have one row per fire")
    matched = h["fire_id"].notna()
    if (h.loc[matched, "distance_m"] > config.MATCH_MAX_DISTANCE_M).any():
        raise ValueError("A matched hotspot is farther than the rule allows")
    if summary["n_hotspots"].sum() != matched.sum():
        raise ValueError("The summary does not add up to the matched hotspots")
    if (summary["detection_duration_robust_h"] > summary["detection_duration_h"]).any():
        raise ValueError("Robust detection duration longer than the gross one")


def write_hotspots(h: gpd.GeoDataFrame, out: Path = config.HOTSPOTS_DIR) -> Path:
    """Write the hotspots as GeoParquet partitioned by the UTC year of detection."""
    if out.exists():
        shutil.rmtree(out)  # rebuilt from scratch: no file of an old run stays behind
    for year, group in h.groupby(h["detected_at"].dt.year):
        part = out / f"year={year}" / "hotspots.parquet"
        part.parent.mkdir(parents=True)
        group = group.reset_index(drop=True)
        group.attrs = h.attrs
        group.to_parquet(part)
        log.info("year=%d: %d hotspots, %d in inventory fires", year, len(group),
                 (group["status"] == "fire").sum())
    log.info("Saved %d hotspots to %s", len(h), out)
    return out


def write_summary(summary: pd.DataFrame, out: Path = config.FIRE_FIRMS_FILE) -> Path:
    """Write the FIRMS summary per fire (no geometry)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    summary.to_parquet(out, index=False)
    log.info("Saved FIRMS summary of %d fires (%d with hotspots) to %s", len(summary),
             (summary["n_hotspots"] > 0).sum(), out)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_hotspots()
