"""Phase 5.1: buildings exposed to each fire (inside or within 100 m of the perimeter).

Inputs: the fires table (3.1) and the harmonised buildings (3.3), in data/interim/.
Outputs, in data/processed/exposure/:
- buildings_exposed/year=YYYY/buildings_exposed.parquet: one row per building x
  fire, with the exposure class, the distance and the building (polygon in 4326);
- fire_exposure.parquet: one row per fire (all 2,705) with the exposure figures;
- overture_exposed.parquet: the same pairs for the Overture buildings of Navarre
  and the Basque Country (contrast only, never added to the figures).

Rule: the whole EFFIS perimeter is used (also the part abroad), measured in the
fire's own UTM zone (buildings, perimeters and 100 m strips all reprojected there). inside = the building touches the burnt polygon (distance
0); within_100m = 0 < distance <= 100 m. The two classes exclude each other.
Unburnt islands are not filled: the polygon keeps its holes, so a building in
an island counts only if it is within 100 m of the burnt edge. A building counts
in every fire it is exposed to (each building once is the rule of 5.2).
Buildings built after the year of the fire (`year_built` > fire year) are left
out of that fire: the cadastre is from 2026 and they did not exist yet. Those of
the same year (only the year is known) and those without a year are kept.

Run: pixi run python -m src.exposure.exposure
"""

import logging
import shutil
import time
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src import config
from src.geo import valid_polygons

log = logging.getLogger(__name__)

BUILDING_COLUMNS = ["building_id", "source", "cadastre", "unit_code", "unit_kind", "ine_code",
                    "unit_name", "province_code", "province_name", "ccaa_code", "ccaa_name",
                    "current_use", "use_class", "residential", "n_dwellings", "condition", "year_built"]


def load_fires(fires_dir: Path) -> gpd.GeoDataFrame:
    """Fires (EPSG:4326, indexed by fire_id) with the year of each fire."""
    fires = gpd.read_parquet(fires_dir, columns=["fire_id", "start_date", "utm_epsg", "geometry"])
    fires["year"] = fires["start_date"].dt.year
    return fires.set_index("fire_id")


def utm_shapes(fires: gpd.GeoDataFrame) -> tuple[dict[int, gpd.GeoSeries], dict[int, gpd.GeoSeries]]:
    """Each perimeter and its 100 m strip in the fire's own UTM zone (reprojected once).

    `buffer()` draws each arc with straight segments that lie slightly inside the
    true circle; 64 segments per quarter circle (default 16) keep the arcs smooth.
    """
    perimeters, strips = {}, {}
    for epsg, group in fires.groupby("utm_epsg"):
        perimeters[int(epsg)] = group.geometry.to_crs(int(epsg))
        strips[int(epsg)] = perimeters[int(epsg)].buffer(config.EXPOSURE_BUFFER_M,
                                                         quad_segs=config.EXPOSURE_BUFFER_QUAD_SEGS)
    return perimeters, strips


def fire_provinces(strips: dict[int, gpd.GeoSeries], boundaries_dir: Path) -> pd.DataFrame:
    """Provinces each strip touches (a 100 m strip may reach a province that did not burn)."""
    prov = gpd.read_parquet(boundaries_dir / "province.parquet", columns=["nationalCode", "geometry"])
    prov["province_code"] = prov["nationalCode"].astype(str).str.zfill(11).str[4:6]
    prov["geometry"] = valid_polygons(prov.geometry)
    prov = prov.to_crs(config.CRS_STORAGE)
    zones = pd.concat([s.to_crs(config.CRS_STORAGE) for s in strips.values()])  # one CRS to join
    zones = gpd.GeoDataFrame(geometry=zones, crs=config.CRS_STORAGE).reset_index(names="fire_id")
    hits = gpd.sjoin(zones, prov[["province_code", "geometry"]], predicate="intersects")
    return hits[["fire_id", "province_code"]].drop_duplicates()


def exposed_pairs(buildings: gpd.GeoDataFrame, fire_ids, fires: gpd.GeoDataFrame,
                  perimeters: dict[int, gpd.GeoSeries],
                  strips: dict[int, gpd.GeoSeries]) -> pd.DataFrame:
    """Exposed building x fire pairs, all in the fire's UTM zone.

    The buildings go to each zone that has fires here; `sjoin` with the 100 m
    strips gives the exposed pairs, and the distance to the perimeter (0 =
    touches it) gives the class.
    """
    zone_of = fires.loc[fire_ids, "utm_epsg"]
    parts = []
    for epsg, ids in zone_of.groupby(zone_of).groups.items():
        epsg = int(epsg)
        b_utm = buildings.geometry.to_crs(epsg)
        zones = gpd.GeoDataFrame({"fire_id": ids}, geometry=strips[epsg].loc[ids].values, crs=epsg)
        cand = gpd.sjoin(gpd.GeoDataFrame(geometry=b_utm), zones, predicate="intersects")
        dist = shapely.distance(b_utm.loc[cand.index].values,
                                perimeters[epsg].loc[cand["fire_id"]].values)
        parts.append(pd.DataFrame({"b_row": cand.index, "fire_id": cand["fire_id"].to_numpy(),
                                   "distance_m": dist}))
    if not parts:
        return pd.DataFrame(columns=["b_row", "fire_id", "distance_m"])
    pairs = pd.concat(parts, ignore_index=True)
    # the drawn strip lies inside the true 100 m circle: this filter changes nothing,
    # it only guarantees the rule (distance <= 100 m) in the output
    return pairs[pairs["distance_m"] <= config.EXPOSURE_BUFFER_M]


def with_buildings(pairs: pd.DataFrame, buildings: gpd.GeoDataFrame,
                   fires: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Attach the exposure class, the fire year and the building attributes to the pairs."""
    b = buildings.loc[pairs["b_row"]].reset_index(drop=True)
    out = gpd.GeoDataFrame(
        {"fire_id": pairs["fire_id"].to_numpy(),
         "year": fires.loc[pairs["fire_id"], "year"].to_numpy(),
         "exposure": np.where(pairs["distance_m"].to_numpy() == 0, "inside", "within_100m"),
         "distance_m": pairs["distance_m"].to_numpy()},
        geometry=b.geometry.values, crs=buildings.crs)
    for col in [c for c in BUILDING_COLUMNS if c in b]:
        out[col] = b[col].to_numpy()
    out["exposure"] = out["exposure"].astype("string")
    return out


def drop_built_after(exposed: gpd.GeoDataFrame) -> tuple[gpd.GeoDataFrame, pd.Series]:
    """Remove the pairs whose building was built after the year of the fire.

    Returns the kept pairs and the number removed per fire. Same year and no year
    are kept (the cadastre gives only the year; a missing year cannot be judged).
    """
    after = (exposed["year_built"] > exposed["year"]).fillna(False).to_numpy()
    removed = exposed.loc[after].groupby("fire_id").size()
    return exposed.loc[~after].reset_index(drop=True), removed


def fire_summary(exposed: gpd.GeoDataFrame, overture: gpd.GeoDataFrame,
                 overture_fires: pd.Index, fire_ids: pd.Index,
                 built_after: pd.Series) -> pd.DataFrame:
    """Exposure figures per fire; every fire gets a row, zeros if nothing is exposed."""
    g = exposed.assign(
        inside=exposed["exposure"] == "inside",
        res_yes=exposed["residential"] == "yes",
        res_no=exposed["residential"] == "no",
        res_unknown=exposed["residential"] == "unknown",
        ruin=(exposed["condition"] == "ruin").fillna(False),
        foral=exposed["cadastre"] != "state",
    ).groupby("fire_id")
    s = pd.DataFrame({
        "n_buildings_exposed": g.size(),
        "n_inside": g["inside"].sum(),
        "n_residential_exposed": g["res_yes"].sum(),
        "n_residential_no": g["res_no"].sum(),
        "n_residential_unknown": g["res_unknown"].sum(),
        "n_dwellings_exposed": g["n_dwellings"].sum(),  # all exposed buildings, any use
        "n_ruin_exposed": g["ruin"].sum(),
        "n_foral": g["foral"].sum(),
    }).reindex(fire_ids, fill_value=0)
    s.index.name = "fire_id"
    s["n_within_100m"] = s["n_buildings_exposed"] - s["n_inside"]
    s["n_built_after"] = built_after.reindex(fire_ids, fill_value=0)  # left out, see drop_built_after
    s["buildings_source"] = np.select(
        [s["n_buildings_exposed"] == 0, s["n_foral"] == 0, s["n_foral"] == s["n_buildings_exposed"]],
        ["none", "state", "foral"], "mixed")
    # Overture: only fires that reach Navarre or the Basque Country; empty elsewhere
    n_ovt = overture.groupby("fire_id").size().reindex(fire_ids, fill_value=0)
    s["n_buildings_overture"] = n_ovt.where(fire_ids.isin(overture_fires)).astype("Int64")
    cols = ["n_buildings_exposed", "n_inside", "n_within_100m", "n_residential_exposed",
            "n_residential_no", "n_residential_unknown", "n_dwellings_exposed", "n_ruin_exposed",
            "n_built_after", "buildings_source", "n_buildings_overture"]
    return s[cols].astype({c: "int64" for c in cols[:9]}).reset_index()


def check(exposed: gpd.GeoDataFrame, summary: pd.DataFrame, n_fires: int) -> None:
    """Stop if the pairs and the summary do not agree."""
    if exposed.duplicated(["fire_id", "building_id"]).any():
        raise ValueError("A building appears twice in the same fire")
    if (exposed["distance_m"] > config.EXPOSURE_BUFFER_M).any():
        raise ValueError("An exposed building is farther than the strip")
    if (exposed["year_built"] > exposed["year"]).fillna(False).any():
        raise ValueError("An exposed building was built after the fire")
    if len(summary) != n_fires or not summary["fire_id"].is_unique:
        raise ValueError("The summary must have one row per fire")
    if summary["n_buildings_exposed"].sum() != len(exposed):
        raise ValueError("The summary does not add up to the pairs")
    res = summary[["n_residential_exposed", "n_residential_no", "n_residential_unknown"]].sum(axis=1)
    if (res != summary["n_buildings_exposed"]).any():
        raise ValueError("yes + no + unknown must equal the exposed buildings")


def write_pairs(exposed: gpd.GeoDataFrame, out: Path) -> Path:
    """Pairs partitioned by fire year (year=YYYY/), with the covering bbox column."""
    if out.exists():
        shutil.rmtree(out)  # rebuilt from scratch: no partition of an old run stays behind
    for year, group in exposed.groupby("year"):
        part = out / f"year={year}" / "buildings_exposed.parquet"
        part.parent.mkdir(parents=True)
        group.drop(columns="year").reset_index(drop=True).to_parquet(part, write_covering_bbox=True)
    return out


def build_exposure(fires_dir: Path = config.FIRES_DIR,
                   buildings_dir: Path = config.BUILDINGS_DIR,
                   overture_file: Path = config.BUILDINGS_OVERTURE_FILE,
                   boundaries_dir: Path = config.BOUNDARIES_DIR,
                   out: Path = config.EXPOSURE_DIR) -> tuple[Path, Path, Path]:
    """Build the exposure tables; returns (pairs dir, per-fire summary, Overture pairs)."""
    out.mkdir(parents=True, exist_ok=True)
    fires = load_fires(fires_dir)
    perimeters, strips = utm_shapes(fires)
    touched = fire_provinces(strips, boundaries_dir)

    parts = []
    for prov, rows in touched.groupby("province_code"):
        part = buildings_dir / f"province={prov}" / "buildings.parquet"
        if not part.exists():  # e.g. a strip reaching a province with no cadastre in the index
            log.info("Province %s: touched by %d fires, no buildings loaded", prov, len(rows))
            continue
        t0 = time.time()
        b = gpd.read_parquet(part, columns=BUILDING_COLUMNS + ["geometry"])
        pairs = exposed_pairs(b, rows["fire_id"], fires, perimeters, strips)
        parts.append(with_buildings(pairs, b, fires))
        log.info("Province %s: %d buildings, %d fires, %d exposed pairs (%.1f s)",
                 prov, len(b), len(rows), len(pairs), time.time() - t0)
    exposed, built_after = drop_built_after(pd.concat(parts, ignore_index=True))
    log.info("Left out %d pairs with buildings built after the year of the fire",
             built_after.sum())

    ovt = gpd.read_parquet(overture_file)
    ovt_fires = touched.loc[touched["province_code"].isin(config.OVERTURE_PROVINCES), "fire_id"].unique()
    ovt_pairs = with_buildings(exposed_pairs(ovt, ovt_fires, fires, perimeters, strips), ovt, fires)

    summary = fire_summary(exposed, ovt_pairs, pd.Index(ovt_fires), fires.index, built_after)
    check(exposed, summary, len(fires))

    pairs_dir = write_pairs(exposed, out / "buildings_exposed")
    summary_file = out / "fire_exposure.parquet"
    summary.to_parquet(summary_file, index=False)
    ovt_file = out / "overture_exposed.parquet"
    ovt_pairs.to_parquet(ovt_file, write_covering_bbox=True)
    log.info("Saved %d exposed pairs (%d inside), %d fires with exposed buildings, "
             "%d Overture pairs", len(exposed), (exposed["exposure"] == "inside").sum(),
             (summary["n_buildings_exposed"] > 0).sum(), len(ovt_pairs))
    return pairs_dir, summary_file, ovt_file


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_exposure()
