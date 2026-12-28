"""Phase 4.4: final fires table, one row per fire with the figures of every source.

Joins by `fire_id` the four tables with one row per fire; nothing is computed again and
the source tables are not modified:
- fires (EFFIS and IGN): perimeter, dates, hectares, main municipality, land cover;
- fire_firms (FIRMS): hotspots, detection durations, maximum radiative power;
- fire_exposure (cadastres; Overture as contrast): exposed buildings and dwellings;
- fire_severity (Sentinel-2, only fires > 500 ha): dNBR, classes and reliability.

`severity_reliability` is empty in the fires of 500 ha or less (severity does not apply)
and "none" in the large fires without severity (no data). The buildings are counted in
every fire they are exposed to: to add them up by territory, use the aggregates.

Output: data/processed/fires/year=YYYY/fires.parquet (EPSG:4326)
Run: python -m src.storage.final_fires   (before src.storage.database)
"""

import logging
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

from src import config
from src.transform.fires import write_fires

log = logging.getLogger(__name__)

# Columns of each table; the rest are control columns and stay in their own table
# (the year is given by the partition, as in the fires table)
FIRES = ["fire_id", "effis_id", "start_date", "end_date", "utm_epsg", "area_total_ha",
         "area_spain_ha", "cross_border", "is_large", "ccaa_code", "ccaa_name",
         "province_code", "province_name", "main_ine_code", "main_municipality",
         "n_municipalities", "pct_broadleaved", "pct_coniferous", "pct_mixed_forest",
         "pct_sclerophyllous", "pct_transitional", "pct_other_natural", "pct_agricultural",
         "pct_artificial", "pct_other_land_cover", "pct_natura2000", "geometry"]
FIRMS = ["fire_id", "n_hotspots", "n_hotspots_snpp", "first_detection_utc",
         "last_detection_utc", "detection_duration_h", "detection_duration_robust_h",
         "max_frp_mw"]
EXPOSURE = ["fire_id", "n_buildings_exposed", "n_inside", "n_within_100m",
            "n_residential_exposed", "n_residential_no", "n_residential_unknown",
            "n_dwellings_exposed", "n_ruin_exposed", "buildings_source", "n_buildings_overture"]
# Prefix: "pct_low" next to the land cover shares (pct_coniferous...) would be unclear
SEVERITY = {"dnbr_mean": "severity_dnbr_mean", "pct_unburnt": "severity_pct_unburnt",
            "pct_low": "severity_pct_low", "pct_moderate_low": "severity_pct_moderate_low",
            "pct_moderate_high": "severity_pct_moderate_high", "pct_high": "severity_pct_high",
            "pct_no_valid_obs": "severity_pct_no_data", "reliability": "severity_reliability",
            "reliability_reason": "severity_reliability_reason"}


def sources(fires: pd.DataFrame) -> pd.Series:
    """Sources that give data to each fire (e.g. "effis,firms,cadastre")."""
    names = pd.Series("effis", index=fires.index)
    for name, contributes in {
        "firms": fires["n_hotspots"] > 0,
        "sentinel2": fires["severity_dnbr_mean"].notna(),
        "cadastre": fires["n_buildings_exposed"] > 0,
    }.items():
        names += np.where(contributes, f",{name}", "")
    return names


def check(final: gpd.GeoDataFrame, fires: pd.DataFrame, firms: pd.DataFrame,
          exposure: pd.DataFrame, severity: pd.DataFrame) -> None:
    """Stop if a fire was lost or repeated, or a total differs from its source table."""
    if final["fire_id"].duplicated().any() or set(final["fire_id"]) != set(fires["fire_id"]):
        raise ValueError("The final table does not have exactly one row per fire")
    for table, columns in ((fires, ["area_total_ha", "area_spain_ha", "is_large"]),
                           (firms, ["n_hotspots", "n_hotspots_snpp"]),
                           (exposure, ["n_buildings_exposed", "n_dwellings_exposed"])):
        for column in columns:
            if not np.isclose(final[column].sum(), table[column].sum()):
                raise ValueError(f"{column}: the total differs from its source table")
    if final["severity_dnbr_mean"].count() != severity["dnbr_mean"].count():
        raise ValueError("Fires with dNBR lost or repeated")
    if not (final["severity_reliability"].notna() == final["is_large"]).all():
        raise ValueError("Severity must be given for the large fires, and only for them")


def build_final_fires() -> Path:
    """Join the four tables and write the final one; returns its folder."""
    fires = gpd.read_parquet(config.FIRES_DIR)
    firms = pd.read_parquet(config.FIRE_FIRMS_FILE)
    exposure = pd.read_parquet(config.EXPOSURE_DIR / "fire_exposure.parquet")
    severity = pd.read_parquet(config.FIRE_SEVERITY_FILE)

    final = fires[FIRES]
    for table in (firms[FIRMS], exposure[EXPOSURE],
                  severity[["fire_id", *SEVERITY]].rename(columns=SEVERITY)):
        # left join: every fire stays, also those without severity
        final = final.merge(table, on="fire_id", how="left", validate="1:1")
    final["sources"] = sources(final)
    final = final[[c for c in final.columns if c != "geometry"] + ["geometry"]]
    final.attrs = fires.attrs

    check(final, fires, firms, exposure, severity)
    write_fires(final, config.FINAL_FIRES_DIR)
    log.info("%s: %d fires, %d columns, %d with severity",
             config.FINAL_FIRES_DIR.relative_to(config.ROOT_DIR), len(final),
             final.shape[1], final["severity_dnbr_mean"].count())
    return config.FINAL_FIRES_DIR


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_final_fires()
