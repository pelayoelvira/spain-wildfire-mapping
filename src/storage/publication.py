"""Phase 7.1: GeoPackage with the layers that pygeoapi publishes (OGC API Features).

One layer per collection:
- fires: the final fires table, one row per fire, with the whole EFFIS perimeter;
- ccaa: totals 2017-2025 per autonomous community;
- ccaa_year: one row per community and year.

GeoParquet stays as the analysis format. The GeoPackage is only for publishing: the
Parquet reader of pygeoapi leaves out the fires that cross the edge of the requested box.
Single buildings are not published, only their figures per fire and community.

Output: data/processed/publication/wildfires.gpkg (longitude/latitude)
Run: python -m src.storage.publication   (after src.storage.database)
"""

import logging
import sqlite3
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src import config

log = logging.getLogger(__name__)

# pygeoapi ignores, without any error, the filters on columns of other types
FILTERABLE_TYPES = ("INTEGER", "REAL", "TEXT")


def simple_types(table: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Dates to ISO 8601 text (UTC) and yes/no columns to 1/0, so pygeoapi can filter them."""
    table = table.copy()
    for column in table.columns.drop("geometry"):
        if isinstance(table[column].dtype, pd.DatetimeTZDtype):
            table[column] = table[column].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        elif table[column].dtype == bool:
            table[column] = table[column].astype("int64")
    return table


def load_fires() -> gpd.GeoDataFrame:
    """Final fires table, with the year of the partition as a normal column."""
    fires = gpd.read_parquet(config.FINAL_FIRES_DIR)
    fires["year"] = fires["year"].astype("int64")
    return simple_types(fires.sort_values("fire_id"))


def load_ccaa() -> gpd.GeoDataFrame:
    """Community totals, with outlines simplified in metres (equal-area projection).

    `coverage_simplify` treats all the communities together: the border between two
    neighbours is simplified once, so no gaps or overlaps appear between them.
    """
    ccaa = gpd.read_parquet(config.AGGREGATES_DIR / "ccaa.parquet")
    outlines = ccaa.geometry.to_crs(config.CRS_EQUAL_AREA)
    simplified = shapely.coverage_simplify(outlines.values, config.PUBLICATION_SIMPLIFY_M)
    ccaa["geometry"] = gpd.GeoSeries(
        simplified, index=ccaa.index, crs=config.CRS_EQUAL_AREA).to_crs(config.CRS_STORAGE)
    return ccaa


def load_ccaa_year(ccaa: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Community x year figures with the outline of the community and a unique id."""
    table = pd.read_parquet(config.AGGREGATES_DIR / "ccaa_year.parquet")
    table["year"] = table["year"].astype("int64")
    table.insert(0, "ccaa_year_id", table["ccaa_code"] + "-" + table["year"].astype(str))
    table = ccaa[["ccaa_code", "geometry"]].merge(table, on="ccaa_code", validate="1:m")
    return table[[c for c in table.columns if c != "geometry"] + ["geometry"]]


def check(path: Path, layers: dict[str, gpd.GeoDataFrame], ids: dict[str, str]) -> None:
    """Read the file again and stop if it differs from the tables or cannot be filtered."""
    for name, table in layers.items():
        saved = gpd.read_file(path, layer=name)
        if len(saved) != len(table) or saved[ids[name]].duplicated().any():
            raise ValueError(f"{name}: rows lost or repeated")
        if saved.crs != config.CRS_STORAGE or not saved.is_valid.all():
            raise ValueError(f"{name}: wrong CRS or invalid geometries")
        for column in table.select_dtypes("number"):
            if not np.isclose(saved[column].sum(), table[column].sum()):
                raise ValueError(f"{name}.{column}: the total has changed")
        with sqlite3.connect(path) as db:
            types = {row[1]: row[2] for row in db.execute(f"PRAGMA table_info({name})")}
        wrong = [c for c in table.columns.drop("geometry")
                 if types[c] not in FILTERABLE_TYPES]
        if wrong:
            raise ValueError(f"{name}: pygeoapi would ignore filters on {wrong}")


def build_publication() -> Path:
    """Write the three layers to one GeoPackage; returns its path."""
    ccaa = load_ccaa()
    layers = {"fires": load_fires(), "ccaa": ccaa, "ccaa_year": load_ccaa_year(ccaa)}
    ids = {"fires": "fire_id", "ccaa": "ccaa_code", "ccaa_year": "ccaa_year_id"}

    path = config.PUBLICATION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)  # rebuilt from scratch, no old layers left
    for name, table in layers.items():
        table.to_file(path, layer=name, driver="GPKG", promote_to_multi=True)
    check(path, layers, ids)
    log.info("%s: %s, %.1f MB", path.relative_to(config.ROOT_DIR),
             ", ".join(f"{n} {len(t)}" for n, t in layers.items()), path.stat().st_size / 1e6)
    return path


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_publication()
