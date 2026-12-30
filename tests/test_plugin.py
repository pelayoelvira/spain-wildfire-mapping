"""Tests of the QGIS plugin that do not need QGIS."""

import pandas as pd
import requests

from qgis_plugin.wildfire_viewer import severity
from src import config


def test_classes_match_the_project():
    """The plugin repeats the names and thresholds of the project: they must be the same."""
    assert [name for name, *_ in severity.CLASSES] == config.DNBR_CLASS_NAMES
    assert [lower for _, lower, *_ in severity.CLASSES[1:]] == config.DNBR_BINS


def test_all_pages_of_the_busiest_selection():
    """Community and year with most fires, in pages of 100 like QGIS: no fire is missing."""
    fires = pd.read_parquet(config.FINAL_FIRES_DIR, columns=["fire_id", "ccaa_name", "year"])
    groups = fires.groupby(["ccaa_name", "year"], observed=True)["fire_id"]
    community, year = groups.size().idxmax()
    expected = set(groups.get_group((community, year)))
    assert len(expected) > 100  # more than one page

    received = []
    while len(received) % 100 == 0:
        page = requests.get(f"{config.API_URL}/collections/fires/items", timeout=60, params={
            "f": "json", "ccaa_name": community, "year": year, "limit": 100,
            "offset": len(received)}).json()["features"]
        received += [fire["properties"]["fire_id"] for fire in page]
        if not page:
            break
    assert len(received) == len(expected)
    assert set(received) == expected
