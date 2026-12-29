"""Tests of the OGC API: real requests, compared with the final fires table.

They only use the API like any other client. Each answer is compared with the same question
asked with GeoPandas to the GeoParquet table, not to the GeoPackage that the server reads,
so the whole path is tested: export, configuration and server.

Run: pixi run serve   (in one terminal)
     pixi run test    (in another one)
"""

import geopandas as gpd
import pytest
import requests
import shapely

from src import config

ITEMS = "collections/fires/items"
COMMUNITY = "Principado de Asturias"
BBOX = (-6.8, 43.2, -6.3, 43.6)  # around Valdés
FIRE_ID = "ES-2023-214617"  # Valdés 2023


def get(path: str, **params) -> dict:
    """Ask the API for one page in JSON; the test fails if the server answers with an error."""
    answer = requests.get(f"{config.API_URL}/{path}", params={"f": "json", **params}, timeout=60)
    answer.raise_for_status()
    return answer.json()


def count(path: str, **filters) -> int:
    """Features that meet the filters: numberMatched counts all of them, not only the page."""
    return get(path, limit=1, **filters)["numberMatched"]


@pytest.fixture(scope="session", autouse=True)
def server() -> None:
    """Stop with a clear message if the server is not running."""
    try:
        requests.get(config.API_URL, timeout=10)
    except requests.ConnectionError:
        pytest.exit("The server is not running: start it with 'pixi run serve'", returncode=1)


@pytest.fixture(scope="session")
def fires() -> gpd.GeoDataFrame:
    """Final fires table, read once for all the tests."""
    table = gpd.read_parquet(config.FINAL_FIRES_DIR)
    table["year"] = table["year"].astype(int)
    return table


def test_collections():
    names = {c["id"] for c in get("collections")["collections"]}
    assert names == {"fires", "ccaa", "ccaa_year"}


def test_filter_by_year(fires):
    assert count(ITEMS, year=2023) == (fires["year"] == 2023).sum()


def test_filter_by_community(fires):
    assert count(ITEMS, ccaa_name=COMMUNITY) == (fires["ccaa_name"] == COMMUNITY).sum()


def test_filter_by_year_and_community(fires):
    expected = ((fires["year"] == 2023) & (fires["ccaa_name"] == COMMUNITY)).sum()
    assert count(ITEMS, year=2023, ccaa_name=COMMUNITY) == expected


def test_bbox_gives_the_fires_that_touch_it(fires):
    features = get(ITEMS, bbox=",".join(map(str, BBOX)), limit=1000)["features"]
    touching = fires.loc[fires.intersects(shapely.box(*BBOX)), "fire_id"]
    assert {f["id"] for f in features} == set(touching)


@pytest.mark.parametrize("column", ["area_total_ha", "n_hotspots", "n_buildings_exposed",
                                    "severity_dnbr_mean"])
def test_one_fire_has_its_figures(fires, column):
    row = fires.set_index("fire_id").loc[FIRE_ID]
    assert get(f"{ITEMS}/{FIRE_ID}")["properties"][column] == row[column]


def test_pages_give_every_fire_once(fires):
    ids = [f["id"] for start in range(0, len(fires), 1000)
           for f in get(ITEMS, limit=1000, offset=start)["features"]]
    assert len(ids) == len(fires)
    assert set(ids) == set(fires["fire_id"])


@pytest.mark.parametrize("collection, rows", [("ccaa", 19), ("ccaa_year", 171)])
def test_community_rows(collection, rows):
    assert count(f"collections/{collection}/items") == rows
