"""harmonise the EFFIS perimeters into the `fires` table of the common model.

Inputs: the EFFIS extract of Spain and the IGN boundaries.
Outputs, in data/interim/:
- fires/year=YYYY/fires.parquet: one row per fire, full perimeter, EPSG:4326;
- fire_municipality.parquet: one row per fire and administrative unit it burnt,
  with the hectares inside Spain (no geometry).

Run: pixi run python -m src.transform.fires
"""

import logging
import shutil
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src import config
from src.geo import area_ha, utm_epsg, valid_polygons

log = logging.getLogger(__name__)

# EFFIS field -> name in the common model. All EFFIS fields arrive as text.
RENAME = {
    "id": "effis_id",
    "FIREDATE": "start_date",
    "FINALDATE": "end_date",
    "LASTUPDATE": "last_update",
    "COUNTRY": "effis_country",
    "PROVINCE": "effis_province",
    "COMMUNE": "effis_commune",
    "AREA_HA": "effis_area_ha",
    "BROADLEA": "pct_broadleaved",
    "CONIFER": "pct_coniferous",
    "MIXED": "pct_mixed_forest",
    "SCLEROPH": "pct_sclerophyllous",
    "TRANSIT": "pct_transitional",
    "OTHERNATLC": "pct_other_natural",
    "AGRIAREAS": "pct_agricultural",
    "ARTIFSURF": "pct_artificial",
    "OTHERLC": "pct_other_land_cover",
    "PERCNA2K": "pct_natura2000",
    "CLASS": "effis_class",
}
DATE_COLUMNS = ["start_date", "end_date", "last_update"]
NUMBER_COLUMNS = ["effis_area_ha"] + [c for c in RENAME.values() if c.startswith("pct_")]

# Order of the columns of the fires table (B.4; FIRMS, severity and exposure
# columns are added by later steps)
FIRE_COLUMNS = [
    "fire_id", "effis_id", "start_date", "end_date", "last_update",
    "utm_epsg", "area_total_ha", "area_spain_ha", "cross_border", "is_large",
    "ccaa_code", "ccaa_name", "province_code", "province_name",
    "main_ine_code", "main_municipality", "n_municipalities",
    "effis_area_ha", "effis_country", "effis_province", "effis_commune", "effis_class",
    *[c for c in NUMBER_COLUMNS if c.startswith("pct_")],
    "sources", "geometry",
]


def clean_effis(effis_file: Path) -> gpd.GeoDataFrame:
    """Read the raw EFFIS perimeters, give them types and names, and run the QC checks."""
    raw = gpd.read_parquet(effis_file)
    gdf = raw.rename(columns=RENAME)
    # EFFIS times are UTC (they match VIIRS satellite passes, C.3). Some values
    # have seconds and milliseconds, others only a date: format="mixed"
    for col in DATE_COLUMNS:
        gdf[col] = pd.to_datetime(gdf[col], format="mixed", utc=True)
    for col in NUMBER_COLUMNS:
        gdf[col] = pd.to_numeric(gdf[col])  # raises if a value is not a number

    # Quality control: each problem is counted and logged, never hidden
    if gdf["effis_id"].duplicated().any():
        raise ValueError("Duplicated EFFIS ids in the raw extract")
    empty = gdf.geometry.is_empty | gdf.geometry.isna()
    invalid = ~gdf.geometry.is_valid & ~empty
    log.info("QC: %d perimeters, %d empty (dropped), %d invalid (repaired), "
             "%d with end before start", len(gdf), empty.sum(), invalid.sum(),
             (gdf["end_date"] < gdf["start_date"]).sum())
    gdf = gdf[~empty].copy()
    gdf["geometry"] = valid_polygons(gdf.geometry)
    gdf.attrs = raw.attrs
    return gdf.to_crs(config.CRS_STORAGE)


def admin_units(boundaries_dir: Path) -> gpd.GeoDataFrame:
    """Municipal layer of the IGN with its codes split and the names of its levels.

    nationalCode = 34 + community (2) + province (2) + unit (5). It is padded to
    11 characters before slicing, so that a code read as a number can never
    lose a leading zero. Unit codes 53xxx are shared land and 54xxx unassigned
    areas (Gibraltar, African islets): neither is an INE municipality.
    """
    def codes(level: str) -> gpd.GeoDataFrame:
        gdf = gpd.read_parquet(boundaries_dir / f"{level}.parquet",
                               columns=["nationalCode", "text", "geometry"])
        gdf["code"] = gdf["nationalCode"].astype(str).str.zfill(11)
        return gdf

    units = codes("municipality")
    units["ccaa_code"] = units["code"].str[2:4]
    units["province_code"] = units["code"].str[4:6]
    units["unit_code"] = units["code"].str[6:]
    prefix = units["unit_code"].str[:2]
    units["unit_kind"] = np.select([prefix == "53", prefix == "54"],
                                   ["shared", "unassigned"], "municipality")
    units["ine_code"] = units["unit_code"].where(units["unit_kind"] == "municipality")
    units = units.rename(columns={"text": "unit_name", "code": "national_code"})

    ccaa = codes("community").assign(ccaa_code=lambda d: d["code"].str[2:4])
    prov = codes("province").assign(province_code=lambda d: d["code"].str[4:6])
    units = units.merge(ccaa[["ccaa_code", "text"]].rename(columns={"text": "ccaa_name"}),
                        on="ccaa_code", how="left", validate="many_to_one")
    units = units.merge(prov[["province_code", "text"]].rename(columns={"text": "province_name"}),
                        on="province_code", how="left", validate="many_to_one")
    if units[["ccaa_name", "province_name"]].isna().any().any():
        raise ValueError("A municipality has a community or province code with no unit")

    units["geometry"] = valid_polygons(units.geometry)  # 5 self-intersections (C.3)
    keep = ["national_code", "unit_code", "unit_kind", "ine_code", "unit_name",
            "ccaa_code", "ccaa_name", "province_code", "province_name", "geometry"]
    return units[keep].to_crs(config.CRS_STORAGE)  # 4258 -> 4326: < 1 m, same frame


def spain_area(fires: gpd.GeoDataFrame, boundaries_dir: Path) -> pd.Series:
    """Hectares of each perimeter inside the IGN boundary of Spain, in its UTM zone."""
    country = gpd.read_parquet(boundaries_dir / "country.parquet")
    spain = valid_polygons(country.geometry).to_crs(config.CRS_STORAGE).iloc[0]
    # The outline of Spain is very detailed (coast): a prepared geometry makes
    # intersects/within fast, and only the perimeters that cross the boundary
    # are actually cut. The rest are either fully inside or fully outside.
    shapely.prepare(spain)
    geoms = fires.geometry.to_numpy()
    touches = shapely.intersects(geoms, spain)
    crosses = touches & ~shapely.within(geoms, spain)
    inside = fires[["geometry"]].copy()
    inside.loc[crosses, "geometry"] = shapely.intersection(geoms[crosses], spain)
    result = pd.Series(0.0, index=fires.index)
    result[touches] = area_ha(inside[touches], fires.loc[touches, "utm_epsg"])
    return result


def fire_units(fires: gpd.GeoDataFrame, units: gpd.GeoDataFrame) -> pd.DataFrame:
    """One row per fire and administrative unit it burnt, with the hectares burnt there.

    `overlay` cuts each perimeter with the municipal boundaries; each piece is
    measured in the UTM zone of its fire.
    """
    pieces = gpd.overlay(fires[["fire_id", "utm_epsg", "geometry"]], units,
                         how="intersection", keep_geom_type=True)
    pieces["burnt_ha"] = area_ha(pieces, pieces["utm_epsg"])
    pieces = pieces[pieces["burnt_ha"] > 0]
    pieces = (pieces.groupby(["fire_id", "national_code"], as_index=False)
              .agg({**{c: "first" for c in units.columns if c not in ("geometry", "national_code")},
                    "burnt_ha": "sum"}))  # a fire cut in several pieces by one unit
    return pieces.sort_values(["fire_id", "burnt_ha"], ascending=[True, False],
                              ignore_index=True)


def largest(table: pd.DataFrame, by: str, names: list[str]) -> pd.DataFrame:
    """For each fire, the value of `by` with the most hectares burnt (and its names)."""
    sums = table.groupby(["fire_id", by, *names], as_index=False)["burnt_ha"].sum()
    sums = sums.sort_values(["fire_id", "burnt_ha", by], ascending=[True, False, True])
    return sums.drop_duplicates("fire_id").set_index("fire_id")[[by, *names]]


def build_fires(effis_file: Path = config.EFFIS_SPAIN_FILE,
                boundaries_dir: Path = config.BOUNDARIES_DIR) -> tuple[Path, Path]:
    """Build the fires table and the fire x municipality table. Returns both paths."""
    gdf = clean_effis(effis_file)
    year = gdf["start_date"].dt.year
    gdf = gdf[year.between(config.YEAR_START, config.YEAR_END)].copy()
    log.info("Period %d-%d: %d perimeters", config.YEAR_START, config.YEAR_END, len(gdf))

    # Each fire is measured in its own UTM zone (Canaries: REGCAN95)
    gdf["utm_epsg"] = utm_epsg(gdf)
    gdf["area_total_ha"] = area_ha(gdf, gdf["utm_epsg"])
    big = gdf[gdf["area_total_ha"] > config.MIN_FIRE_AREA_HA].copy()
    big["area_spain_ha"] = spain_area(big, boundaries_dir)
    log.info("> %d ha: %d perimeters, %d touching Spain", config.MIN_FIRE_AREA_HA,
             len(big), (big["area_spain_ha"] > 0).sum())

    # Inventory: > 30 ha in total and at least one MODIS pixel inside Spain
    fires = big[big["area_spain_ha"] >= config.MIN_SPAIN_AREA_HA].copy()
    fires["fire_id"] = ("ES-" + fires["start_date"].dt.year.astype(str)
                        + "-" + fires["effis_id"])
    fires["cross_border"] = (fires["area_total_ha"] - fires["area_spain_ha"]
                             > config.CROSS_BORDER_TOLERANCE_HA)
    fires["is_large"] = fires["area_total_ha"] > config.LARGE_FIRE_AREA_HA

    # Administrative assignment: the community and province with the most
    # hectares burnt; the main municipality only among real municipalities
    # (shared land stays in fire_municipality only)
    units = admin_units(boundaries_dir)
    fm = fire_units(fires, units)
    if (fm["unit_kind"] == "unassigned").any():
        raise ValueError("A fire burnt an unassigned area (Gibraltar, islets): check it")
    real = fm[fm["unit_kind"] == "municipality"]
    fires = fires.set_index("fire_id")
    fires = fires.join(largest(fm, "ccaa_code", ["ccaa_name"]))
    fires = fires.join(largest(fm, "province_code", ["province_name"]))
    fires = fires.join(largest(real, "ine_code", ["unit_name"])
                       .rename(columns={"ine_code": "main_ine_code",
                                        "unit_name": "main_municipality"}))
    fires["n_municipalities"] = real.groupby("fire_id").size().reindex(fires.index).fillna(0).astype(int)
    fires["sources"] = "effis"
    fires = fires.reset_index()[FIRE_COLUMNS].sort_values("start_date", ignore_index=True)
    fm = fm.merge(fires[["fire_id", "start_date"]], on="fire_id")
    fm.insert(1, "year", fm.pop("start_date").dt.year)

    check(fires, fm)
    fires.attrs = {**{f"effis_{k}": v for k, v in gdf.attrs.items()},
                   "boundaries_sha256": config.BOUNDARIES_SHA256,
                   "criteria": {"years": [config.YEAR_START, config.YEAR_END],
                                "min_fire_ha": config.MIN_FIRE_AREA_HA,
                                "min_spain_ha": config.MIN_SPAIN_AREA_HA,
                                "large_fire_ha": config.LARGE_FIRE_AREA_HA,
                                "cross_border_tolerance_ha": config.CROSS_BORDER_TOLERANCE_HA}}
    return write_fires(fires), write_fire_municipality(fm)


def check(fires: gpd.GeoDataFrame, fm: pd.DataFrame) -> None:
    """Consistency checks of the two tables; raise on any failure."""
    if fires["fire_id"].duplicated().any():
        raise ValueError("Duplicated fire_id")
    required = ["fire_id", "start_date", "utm_epsg", "area_total_ha", "area_spain_ha",
                "ccaa_code", "province_code"]
    if fires[required].isna().any().any():
        raise ValueError("Missing values in required fire columns")
    # The pieces of each fire must add up to its area inside Spain
    sums = fm.groupby("fire_id")["burnt_ha"].sum().reindex(fires["fire_id"]).to_numpy()
    diff = np.abs(sums - fires["area_spain_ha"].to_numpy())
    log.info("fire_municipality vs area_spain_ha: max difference %.4f ha", diff.max())
    if (diff > 0.01 * np.maximum(1, fires["area_spain_ha"].to_numpy())).any():
        raise ValueError("fire_municipality does not add up to area_spain_ha")


def write_fires(fires: gpd.GeoDataFrame, out: Path = config.FIRES_DIR) -> Path:
    """Write the fires as GeoParquet partitioned by year (year=YYYY/fires.parquet)."""
    if out.exists():
        shutil.rmtree(out)  # rebuilt from scratch: no file of an old run stays behind
    for year, group in fires.groupby(fires["start_date"].dt.year):
        part = out / f"year={year}" / "fires.parquet"
        part.parent.mkdir(parents=True)
        group = group.reset_index(drop=True)
        group.attrs = fires.attrs
        group.to_parquet(part)
        log.info("year=%d: %d fires (%d > %d ha), %.0f ha in Spain", year, len(group),
                 group["is_large"].sum(), config.LARGE_FIRE_AREA_HA, group["area_spain_ha"].sum())
    log.info("Saved %d fires (%d large, %.0f ha in Spain) to %s", len(fires),
             fires["is_large"].sum(), fires["area_spain_ha"].sum(), out)
    return out


def write_fire_municipality(fm: pd.DataFrame,
                            out: Path = config.FIRE_MUNICIPALITY_FILE) -> Path:
    """Write the fire x administrative unit table (one row per fire and unit)."""
    out.parent.mkdir(parents=True, exist_ok=True)
    fm.to_parquet(out, index=False)
    log.info("Saved %d fire x unit rows (%s) to %s", len(fm),
             fm["unit_kind"].value_counts().to_dict(), out)
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_fires()
