"""Phase 4.2: severity table, one row per large fire, with its reliability.

Reads the JSON files written by `src.raster.severity` (nothing is computed again) and
writes `data/processed/severity/fire_severity.parquet`. The fires table is not
modified: both are joined by `fire_id` in the final table (4.4).

Reliability: high, medium, low or none (limits in config). The figures of a fire
with reliability "none" are left empty, so that they cannot be used by mistake; its
`reliability_reason` says why.

Run: python -m src.raster.severity_table
"""

import json
import logging
from pathlib import Path

import pandas as pd

from src import config

log = logging.getLogger(__name__)

CLASS_COLUMNS = [f"pct_{name.replace('-', '_')}" for name in config.DNBR_CLASS_NAMES]
FIGURES = ["dnbr_mean", *CLASS_COLUMNS]


def read_record(path: Path) -> dict:
    """Row of one fire from its JSON file."""
    record = json.loads(path.read_text())
    row = {"fire_id": record["fire_id"], "collection": record["collection"]}
    for name in ("pre", "post"):
        dates = [d["date"] for d in record["windows"][name]["dates"] if d["usable"]]
        row[f"n_dates_{name}"] = len(dates)
        row[f"first_date_{name}"] = min(dates, default=None)
        row[f"last_date_{name}"] = max(dates, default=None)
    for column in [*FIGURES, "pct_no_valid_obs", "pct_no_valid_obs_pre", "pct_no_valid_obs_post"]:
        row[column] = record.get(column)
    row["no_severity_reason"] = record.get("reason")
    return row


def reliability(row: pd.Series) -> tuple[str, str]:
    """Reliability level of one fire and the reason of the level."""
    if pd.notna(row["no_severity_reason"]):
        return "none", row["no_severity_reason"]
    missing = row["pct_no_valid_obs"]
    dates = f"{row['n_dates_pre']} + {row['n_dates_post']} dates"
    detail = f"{dates}, {missing:.1f} % of the burnt area without data"
    if missing > config.SEVERITY_MAX_MISSING_PCT:
        return "none", detail
    if row["area_spain_ha"] < config.RELIABILITY_MIN_AREA_SPAIN_HA:
        return "low", f"{row['area_spain_ha']:.1f} ha in Spain"
    enough_dates = min(row["n_dates_pre"], row["n_dates_post"]) >= config.RELIABILITY_MIN_DATES
    if enough_dates and missing < config.RELIABILITY_HIGH_MAX_MISSING_PCT:
        return "high", detail
    if not enough_dates and missing < config.RELIABILITY_MEDIUM_MAX_MISSING_PCT:
        return "medium", detail
    return "low", detail


def check(table: pd.DataFrame, large: pd.DataFrame) -> None:
    """Stop if the table is not one complete row per large fire."""
    if set(table["fire_id"]) != set(large["fire_id"]) or table["fire_id"].duplicated().any():
        raise ValueError("The table does not have exactly one row per large fire")
    with_figures = table["reliability"] != "none"
    # fires without dates have no share of missing data: NaN, and the comparison is False
    if not ((table["pct_no_valid_obs"] <= config.SEVERITY_MAX_MISSING_PCT) == with_figures).all():
        raise ValueError("A fire with enough data has no severity, or the other way round")
    if not (table[FIGURES].notna().all(axis=1) == with_figures).all():
        raise ValueError("Severity figures missing, or present in a fire without severity")
    total = table.loc[with_figures, CLASS_COLUMNS].sum(axis=1)
    if ((total - 100).abs() > 0.05).any():
        raise ValueError("The severity classes of some fire do not add up to 100 %")
    for fire_id in table.loc[with_figures, "fire_id"]:
        if not (config.SEVERITY_DIR / f"{fire_id}_dnbr.tif").exists():
            raise ValueError(f"{fire_id}: raster missing")


def build_fire_severity() -> Path:
    """Join the statistics of every large fire in one table; returns its path."""
    fires = pd.read_parquet(config.FIRES_DIR, columns=["fire_id", "area_spain_ha", "is_large"])
    large = fires[fires["is_large"]]
    table = pd.DataFrame([read_record(p) for p in sorted(config.SEVERITY_DIR.glob("ES-*.json"))])
    table = table.merge(large[["fire_id", "area_spain_ha"]], on="fire_id", validate="1:1")

    levels = [reliability(row) for _, row in table.iterrows()]
    table["reliability"] = [level for level, _ in levels]
    table["reliability_reason"] = [reason for _, reason in levels]
    table.loc[table["reliability"] == "none", FIGURES] = None
    table[FIGURES] = table[FIGURES].astype("float64")
    for column in table.filter(regex="^(first|last)_date_").columns:
        table[column] = pd.to_datetime(table[column])
    # area_spain_ha is only needed for the level: it already is in the fires table
    table = table.drop(columns=["no_severity_reason", "area_spain_ha"])

    check(table, large)
    table.to_parquet(config.FIRE_SEVERITY_FILE, index=False)
    log.info("%s: %d fires, reliability %s", config.FIRE_SEVERITY_FILE.name, len(table),
             table["reliability"].value_counts().to_dict())
    return config.FIRE_SEVERITY_FILE


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    build_fire_severity()
