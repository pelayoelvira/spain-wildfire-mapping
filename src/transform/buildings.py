"""Phase 3.3: harmonise the cadastral buildings into one common building model.

Inputs: the Cadastre zips of Phase 2B.4 (state + four foral cadastres, listed in
the national index), the IGN municipal layer and the Overture extract (2B.5).
Outputs, in data/interim/:
- buildings/province=XX/buildings.parquet: one row per cadastral building, in
  EPSG:4326 with a covering `bbox` column, partitioned by province (buildings
  have no year; exposure reads the provinces a fire touches);
- buildings_overture.parquet: Overture buildings of Navarre and the Basque
  Country in the same model, kept apart (contrast only, never in the figures).

Municipality of each building:
- state cadastre: the zip it comes from (one zip per municipality, mapped to
  INE with the official code table in Phase 2B.4);
- foral cadastres: its position (point inside the building within the IGN
  municipalities), because Gipuzkoa gives no code and three Álava codes are
  not INE. Buildings that fall outside the units the index assigns to that
  cadastre (e.g. the Treviño enclave of Burgos) are dropped: the state
  cadastre covers them.

Residential status: by use; without use, by dwellings (>= 1 yes, 0 no); with
neither, "unknown" (never "no"). Ruins are kept and flagged (`condition`).
Year of construction (`year_built`): state cadastre and Navarre `beginning`, Álava
`dateOfConstruction`; missing in Bizkaia (empty) and Gipuzkoa (no field).

Run: pixi run python -m src.transform.buildings
"""

import logging
import shutil
import zipfile
from pathlib import Path

import duckdb
import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely

from src import config
from src.geo import valid_polygons
from src.transform.fires import admin_units

log = logging.getLogger(__name__)

# INSPIRE `currentUse` codes (state cadastre) -> short use classes
USE_CLASSES = {
    "1_residential": "residential",
    "2_agriculture": "agriculture",
    "3_industrial": "industrial",
    "4_1_office": "office",
    "4_2_retail": "retail",
    "4_3_publicServices": "public_services",
}
FIELDS = ["localId", "currentUse", "numberOfDwellings", "conditionOfConstruction", "beginning"]
# Álava gives the construction date as dateOfConstruction/DateOfEvent/anyPoint, which GDAL
# names "anyPoint" (its renovation date gets the long name "dateOfRenovation|...|anyPoint")
YEAR_FIELD_ALIASES = {"anyPoint": "beginning"}
UNIT_COLUMNS = ["unit_code", "unit_kind", "ine_code", "unit_name", "province_code",
                "province_name", "ccaa_code", "ccaa_name"]
COLUMNS = ["building_id", "source", "cadastre", *UNIT_COLUMNS, "current_use", "use_class",
           "residential", "n_dwellings", "condition", "year_built", "geometry"]
MIN_IN_PROVINCE = 0.98  # share of buildings that must fall in their own province


def building_gmls(zip_path: Path) -> list[str]:
    """GML files with the Building layer inside a zip (not parts or other constructions)."""
    with zipfile.ZipFile(zip_path) as z:
        return [n for n in z.namelist() if n.lower().endswith(".gml")
                and "buildingpart" not in n.lower() and "otherconstruction" not in n.lower()
                and not n.endswith("BUO.gml")]


def read_zip(zip_path: Path) -> gpd.GeoDataFrame:
    """Read the Building layer of every GML in a zip, in place, and reproject to 4326.

    Each cadastre has its own fields: only those of FIELDS that exist are read,
    and the missing ones are added empty, so that every zip has the same columns.
    """
    parts = []
    for gml in building_gmls(zip_path):
        src = f"/vsizip/{zip_path}/{gml}"
        fields = list(pyogrio.read_info(src, layer="Building")["fields"])
        aliases = {a: f for a, f in YEAR_FIELD_ALIASES.items() if a in fields and f not in fields}
        gdf = pyogrio.read_dataframe(src, layer="Building", use_arrow=True,
                                     columns=[f for f in FIELDS if f in fields] + list(aliases))
        gdf = gdf.rename(columns=aliases)
        for f in FIELDS:
            if f not in gdf:
                gdf[f] = None
        parts.append(gdf[FIELDS + ["geometry"]].to_crs(config.CRS_STORAGE))
    return pd.concat(parts, ignore_index=True)


def text(s: pd.Series) -> pd.Series:
    """Strip text and turn empty values and '-' into missing."""
    s = s.astype("string").str.strip()
    return s.mask(s.isin(["", "-"]))


def common_model(gdf: gpd.GeoDataFrame, cadastre: str, id_prefix: str | None = None
                 ) -> gpd.GeoDataFrame:
    """Raw cadastral fields -> common building model (without the unit columns).

    building_id = prefix + localId. The prefix is the cadastre, plus the cadastral
    municipality code in the state cadastre, where some generic references
    (e.g. 00010010000000) repeat in several municipalities.
    """
    out = gpd.GeoDataFrame(geometry=gdf.geometry, crs=gdf.crs)
    out["building_id"] = (id_prefix or cadastre) + ":" + text(gdf["localId"])
    out["source"] = "cadastre"
    out["cadastre"] = cadastre
    out["current_use"] = text(gdf["currentUse"])
    out["use_class"] = out["current_use"].map(USE_CLASSES).astype("string")
    out["n_dwellings"] = pd.to_numeric(gdf["numberOfDwellings"], errors="coerce").astype("Int64")
    out["condition"] = text(gdf["conditionOfConstruction"])
    out["residential"] = residential_status(out["current_use"], out["n_dwellings"])
    out["year_built"] = construction_year(gdf["beginning"])
    return out


def construction_year(s: pd.Series) -> pd.Series:
    """Year of the construction date (text or datetime); '--01-01' (no year) -> missing."""
    year = pd.to_numeric(text(s.astype("string")).str[:4], errors="coerce").astype("Int64")
    return year.mask(year > pd.Timestamp.now().year)  # a year in the future is not a date


def residential_status(use: pd.Series, dwellings: pd.Series) -> pd.Series:
    """yes / no / unknown: the use decides; without use, the dwellings; else unknown."""
    has_use = use.notna().to_numpy()
    has_dw = dwellings.notna().to_numpy()
    dw = dwellings.fillna(0).to_numpy()
    status = np.select(
        [has_use & (use == "1_residential").fillna(False).to_numpy(), has_use,
         has_dw & (dw >= 1), has_dw],
        ["yes", "no", "yes", "no"], "unknown")
    return pd.Series(status, index=use.index, dtype="string")


def clean_geometries(gdf: gpd.GeoDataFrame, label: str) -> gpd.GeoDataFrame:
    """Drop empty geometries and repair invalid ones (polygonal parts only)."""
    empty = gdf.geometry.is_empty | gdf.geometry.isna()
    gdf = gdf[~empty].copy()
    invalid = ~gdf.geometry.is_valid
    if invalid.any():
        gdf["geometry"] = valid_polygons(gdf.geometry)
    types = set(gdf.geometry.geom_type.unique())
    if not types <= {"Polygon", "MultiPolygon"}:
        raise ValueError(f"{label}: unexpected geometry types {types}")
    if empty.any() or invalid.any():
        log.info("%s: %d empty dropped, %d invalid repaired", label, empty.sum(), invalid.sum())
    return gdf


def province_shapes(boundaries_dir: Path) -> dict[str, shapely.Geometry]:
    """IGN province polygons in 4326, prepared for fast point-in-polygon tests."""
    prov = gpd.read_parquet(boundaries_dir / "province.parquet", columns=["nationalCode", "geometry"])
    prov["province_code"] = prov["nationalCode"].astype(str).str.zfill(11).str[4:6]
    prov["geometry"] = valid_polygons(prov.geometry)
    prov = prov.to_crs(config.CRS_STORAGE)
    shapes = dict(zip(prov["province_code"], prov.geometry))
    for g in shapes.values():
        shapely.prepare(g)
    return shapes


def state_buildings(index: pd.DataFrame, units: pd.DataFrame,
                    provinces: dict[str, shapely.Geometry]):
    """State cadastre, one province at a time: yields (province code, buildings)."""
    # the index code of a state zip is the IGN unit code (INE, or 53xxx for shared land)
    state = index[index["cadastre"] == "state"].rename(columns={"ine_code": "unit_code"})
    state = state.merge(units.drop(columns="geometry"), on="unit_code", how="left",
                        validate="many_to_one")
    if state["unit_kind"].isna().any():
        raise ValueError("A state zip has a code that is not an IGN unit")
    for prov, rows in state.groupby("province_code"):
        parts = []
        for row in rows.drop_duplicates("file").itertuples():
            gdf = common_model(read_zip(config.ROOT_DIR / row.file), "state",
                               id_prefix=f"state:{row.cadastre_code}")
            for col in UNIT_COLUMNS:
                gdf[col] = getattr(row, col)
            parts.append(gdf)
        gdf = clean_geometries(pd.concat(parts, ignore_index=True), f"province {prov}")
        pts = gdf.geometry.representative_point()
        inside = shapely.contains_xy(provinces[prov], pts.x.to_numpy(), pts.y.to_numpy()).mean()
        if inside < MIN_IN_PROVINCE:
            raise ValueError(f"Province {prov}: only {inside:.1%} of its buildings inside it")
        log.info("Province %s (state): %d zips, %d buildings, %.2f %% inside the province",
                 prov, rows["file"].nunique(), len(gdf), 100 * inside)
        yield prov, gdf


def by_position(gdf: gpd.GeoDataFrame, units: gpd.GeoDataFrame) -> pd.Series:
    """unit_code of the IGN unit that contains a point inside each building (NA if none)."""
    pts = gpd.GeoDataFrame(geometry=gdf.geometry.representative_point(), crs=gdf.crs)
    hit = gpd.sjoin(pts, units[["unit_code", "geometry"]], predicate="within", how="left")
    hit = hit[~hit.index.duplicated()]  # a point exactly on a shared edge: first unit
    return hit["unit_code"].reindex(gdf.index)


def foral_buildings(index: pd.DataFrame, units: gpd.GeoDataFrame, cadastre: str) -> gpd.GeoDataFrame:
    """One foral cadastre: read its files, place each building by position, keep served units."""
    rows = index[index["cadastre"] == cadastre]
    files = rows["file"].drop_duplicates()
    gdf = pd.concat([common_model(read_zip(config.ROOT_DIR / f), cadastre) for f in files],
                    ignore_index=True)
    gdf = clean_geometries(gdf, cadastre)
    gdf["unit_code"] = by_position(gdf, units)
    placed = gdf["unit_code"].map(units.set_index("unit_code")["province_code"])
    shares = placed.value_counts(dropna=False, normalize=True)
    own = config.CATASTRO_FORAL_PROVINCES  # province -> cadastre
    own_prov = [p for p, c in own.items() if c == cadastre][0]
    if shares.get(own_prov, 0) < 0.99 and cadastre == "gipuzkoa":
        # EPSG:3042 has north-east axis order: a swapped read would land elsewhere
        raise ValueError(f"Gipuzkoa: only {shares.get(own_prov, 0):.1%} in province {own_prov}")
    served = gdf["unit_code"].isin(rows["ine_code"])
    log.info("%s: %d files, %d buildings read, %.2f %% in province %s; %d in the %d units "
             "of the index, %d dropped (other units or no unit)", cadastre, len(files),
             len(gdf), 100 * shares.get(own_prov, 0), own_prov, served.sum(),
             rows["ine_code"].nunique(), (~served).sum())
    return gdf[served].merge(units.drop(columns="geometry"), on="unit_code", how="left")


def overture_buildings(raw_file: Path, units: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Overture extract -> same model, only buildings in Navarre and the Basque Country."""
    raw = gpd.read_parquet(raw_file)
    out = gpd.GeoDataFrame(geometry=raw.geometry, crs=raw.crs).to_crs(config.CRS_STORAGE)
    out["building_id"] = "overture:" + raw["id"]
    out["source"] = "overture"
    out["cadastre"] = pd.NA
    out["current_use"] = text(raw["class"])  # Overture class (house, apartments...)
    out["use_class"] = text(raw["subtype"])  # Overture subtype (residential, industrial...)
    # subtype decides; when it is missing, class is missing too (checked): unknown
    out["residential"] = pd.Series(
        np.select([out["use_class"].eq("residential").fillna(False), out["use_class"].notna()],
                  ["yes", "no"], "unknown"), index=out.index, dtype="string")
    out["n_dwellings"] = pd.array([pd.NA] * len(out), dtype="Int64")  # not in Overture
    out["condition"] = pd.NA
    out["year_built"] = pd.array([pd.NA] * len(out), dtype="Int64")  # not in Overture
    out["dataset"] = text(raw["dataset"])  # original source: OSM, IGN, Microsoft...
    out = clean_geometries(out, "overture")
    out["unit_code"] = by_position(out, units)
    out = out.merge(units.drop(columns="geometry"), on="unit_code", how="left")
    keep = out["province_code"].isin(config.OVERTURE_PROVINCES)
    log.info("Overture: %d buildings, %d in Navarre and the Basque Country, %d dropped "
             "(France, Burgos...)", len(out), keep.sum(), (~keep).sum())
    out = out[keep].reset_index(drop=True)
    out = out[[c for c in COLUMNS if c != "geometry"] + ["dataset", "geometry"]]
    out.attrs = {**raw.attrs, "kept_provinces": list(config.OVERTURE_PROVINCES)}
    return out


def write_province(gdf: gpd.GeoDataFrame, prov: str, attrs: dict, out: Path) -> None:
    """One partition: province=XX/buildings.parquet, with the covering bbox column."""
    if gdf["building_id"].isna().any():
        raise ValueError(f"Province {prov}: buildings without localId")
    if not gdf["building_id"].is_unique:
        raise ValueError(f"Province {prov}: duplicated building ids")
    if (gdf["province_code"] != prov).any():
        raise ValueError(f"Province {prov}: rows of another province")
    part = out / f"province={prov}" / "buildings.parquet"
    part.parent.mkdir(parents=True)
    gdf = gdf[COLUMNS].reset_index(drop=True)
    gdf.attrs = attrs
    gdf.to_parquet(part, write_covering_bbox=True)  # bbox -> row-group pruning in DuckDB


def check(out: Path) -> pd.DataFrame:
    """Checks over the whole written table with DuckDB; returns % unknown per community."""
    con = duckdb.connect()
    src = f"read_parquet('{out}/*/*.parquet', hive_partitioning=true)"
    n, n_ids = con.sql(f"SELECT count(*), count(DISTINCT building_id) FROM {src}").fetchall()[0]
    if n != n_ids:
        raise ValueError(f"{n - n_ids} building ids are repeated across provinces")
    summary = con.sql(f"""
        SELECT ccaa_name, count(*) AS buildings,
               round(100 * avg((residential = 'yes')::int), 1) AS pct_residential,
               round(100 * avg((residential = 'unknown')::int), 1) AS pct_unknown,
               round(100 * avg((condition = 'ruin')::int), 2) AS pct_ruin
        FROM {src} GROUP BY ccaa_name ORDER BY buildings DESC""").df()
    log.info("Checked %d buildings, all ids unique", n)
    years = con.sql(f"""
        SELECT cadastre, count(*) AS buildings, round(100 * avg((year_built IS NULL)::int), 2)
               AS pct_no_year, min(year_built) AS min_year, max(year_built) AS max_year
        FROM {src} GROUP BY cadastre ORDER BY buildings DESC""").df()
    log.info("Year of construction by cadastre:\n%s", years.to_string(index=False))
    return summary


def build_buildings(index_file: Path = config.CATASTRO_INDEX_FILE,
                    boundaries_dir: Path = config.BOUNDARIES_DIR,
                    out: Path = config.BUILDINGS_DIR,
                    overture_out: Path = config.BUILDINGS_OVERTURE_FILE) -> tuple[Path, Path]:
    """Build the harmonised building tables; returns (buildings dir, Overture file)."""
    index = pd.read_csv(index_file, dtype={"ine_code": str, "cadastre_code": str})
    units = admin_units(boundaries_dir)[UNIT_COLUMNS + ["geometry"]]
    attrs = {"source_index": str(index_file.relative_to(config.ROOT_DIR)),
             "source_zips": int(index["file"].nunique()),
             "boundaries_sha256": config.BOUNDARIES_SHA256,
             "municipality_rule": "state: zip + official code table; foral: by position",
             "residential_rule": "use; without use dwellings >= 1; neither: unknown",
             "crs_note": "stored in EPSG:4326; measured in each fire's UTM zone (Phase 5)"}

    if out.exists():
        shutil.rmtree(out)  # rebuilt from scratch: no partition of an old run stays behind
    for prov, gdf in state_buildings(index, units, province_shapes(boundaries_dir)):
        if prov in config.CATASTRO_FORAL_PROVINCES:
            raise ValueError(f"State zip in foral province {prov}")
        write_province(gdf, prov, attrs, out)
    for prov, cadastre in config.CATASTRO_FORAL_PROVINCES.items():
        gdf = foral_buildings(index, units, cadastre)
        if gdf["province_code"].nunique() > 1:
            raise ValueError(f"{cadastre}: buildings kept in several provinces")
        write_province(gdf, prov, attrs, out)
        log.info("Province %s (%s): %d buildings", prov, cadastre, len(gdf))

    summary = check(out)
    log.info("Buildings per community (%% residential, %% unknown, %% ruin):\n%s",
             summary.to_string(index=False))

    raw_overture = sorted(config.OVERTURE_DIR.glob("buildings_navarre_basque_*.parquet"))[-1]
    overture = overture_buildings(raw_overture, units)
    overture.to_parquet(overture_out, write_covering_bbox=True)
    log.info("Saved %d Overture buildings to %s", len(overture), overture_out)
    return out, overture_out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_buildings()
