"""Extract: NASA FIRMS active fires (VIIRS 375 m) for Spain.

Downloads the hotspots of the three VIIRS satellites in the boxes of Spain
(the same as EFFIS), in requests of 5 days, and keeps every answer as a CSV
(cache: a request already on disk is not repeated, so a cut download resumes).
Then joins the CSVs into a GeoParquet partitioned by year, without transforming
the data (all columns and rows, EPSG:4326).

The key is read from .env (FIRMS_MAP_KEY). It is part of the request URL, so
URLs are never logged and the key is removed from any error message.

Run:
  pixi run python -m src.ingest.firms download [--first 2025-01-01 --last 2025-12-31]
  pixi run python -m src.ingest.firms parquet
"""

import argparse
import csv
import io
import json
import logging
import os
import shutil
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import pandas as pd
import requests
from dotenv import load_dotenv

from src import config

log = logging.getLogger(__name__)

HEADER_START = "latitude,"  # every valid answer starts like this
# Columns read as text so they are stored exactly as FIRMS sends them
TEXT_COLUMNS = {c: str for c in
                ("acq_date", "satellite", "instrument", "confidence", "version", "daynight")}


def map_key() -> str:
    """FIRMS key from .env (never from the code)."""
    load_dotenv(config.ROOT_DIR / ".env")
    key = os.environ.get("FIRMS_MAP_KEY", "").strip()
    if not key:
        raise RuntimeError(f"FIRMS key not found. Request a free one at\n"
                           f"  {config.FIRMS_URL}/api/map_key/\nand save it in "
                           f"{config.ROOT_DIR / '.env'} as\n  FIRMS_MAP_KEY=your_key")
    return key


def firms_get(path: str, key: str) -> str:
    """GET a FIRMS path ({key} marks where the key goes); errors never show the key."""
    try:
        r = requests.get(f"{config.FIRMS_URL}/{path.format(key=key)}", timeout=180)
        r.raise_for_status()
    except requests.RequestException as e:
        raise RuntimeError(str(e).replace(key, "***")) from None
    return r.text


def transactions_used(key: str) -> int:
    """Transactions spent by the key in the last 10 minutes."""
    status = json.loads(firms_get("mapserver/mapkey_status/?MAP_KEY={key}", key))
    return int(status["current_transactions"])


def wait_for_quota(key: str) -> None:
    """Sleep while the key is close to the limit of transactions per 10 minutes."""
    while (used := transactions_used(key)) > config.FIRMS_TRANSACTION_LIMIT - config.FIRMS_TRANSACTION_MARGIN:
        log.info("%d transactions used in the last 10 min: waiting 60 s", used)
        time.sleep(60)


def availability(key: str) -> dict[str, tuple[date, date]]:
    """First and last day of every VIIRS product (SP = standard, NRT = near real time)."""
    table = pd.read_csv(io.StringIO(firms_get("api/data_availability/csv/{key}/ALL", key)))
    table = table[table["data_id"].str.startswith("VIIRS")]
    return {row.data_id: (date.fromisoformat(row.min_date), date.fromisoformat(row.max_date))
            for row in table.itertuples()}


def choose_product(satellite: str, start: date, end: date,
                   avail: dict[str, tuple[date, date]]) -> str | None:
    """Product for a block of days: SP if it covers the block, NRT only where SP does not.

    Returns None if the satellite was not flying yet (block before its first day).
    """
    sp, nrt = avail.get(f"{satellite}_SP"), avail.get(f"{satellite}_NRT")
    if sp and end < sp[0] and not (nrt and nrt[0] <= start):
        return None  # before the satellite started (e.g. NOAA-20 before April 2018)
    if sp and end <= sp[1]:
        return f"{satellite}_SP"  # a block that starts before sp[0] gets the days available
    if nrt and nrt[0] <= start and end <= nrt[1]:
        return f"{satellite}_NRT"
    raise RuntimeError(f"No FIRMS product covers {satellite} {start}..{end}: check availability")


def plan_requests(first: date, last: date, avail: dict) -> list[dict]:
    """One request per satellite, box and block of 5 days overlapping [first, last].

    Blocks are aligned to FIRMS_FIRST_DAY, so a partial run (e.g. one year)
    asks for exactly the same blocks as the full run and its cache is reused.
    """
    step = timedelta(days=config.FIRMS_DAYS_PER_REQUEST)
    start = date.fromisoformat(config.FIRMS_FIRST_DAY)
    period_end = date.fromisoformat(config.FIRMS_LAST_DAY)
    requests_ = []
    while start <= period_end:
        end = min(start + step - timedelta(days=1), period_end)
        if end >= first and start <= last:
            for satellite in config.FIRMS_SATELLITES:
                product = choose_product(satellite, start, end, avail)
                if product is None:
                    continue
                for box_name, bbox in config.SPAIN_BBOXES.items():
                    requests_.append({"product": product, "box": box_name, "bbox": bbox,
                                      "start": start, "days": (end - start).days + 1})
        start += step
    return requests_


def csv_path(req: dict) -> Path:
    """Where the answer of a request is cached."""
    return config.FIRMS_CSV_DIR / req["product"] / req["box"] / f"{req['start']}.csv"


def validate_csv(text: str) -> int:
    """Check an answer is a complete FIRMS CSV and return its number of rows.

    Errors come as plain text with HTTP 200, so the header is checked. FIRMS
    sends no size (chunked answer) and its last line has no newline, so a cut is
    detected by the rows themselves: a row with fewer fields or an empty field
    (FIRMS has no empty fields), a last field (`type`) that is not 0-3 (cut
    inside it), or a final newline (cut just at the end of a row).
    """
    if not text.startswith(HEADER_START):
        raise ValueError(f"Not a FIRMS CSV: {text[:150]!r}")
    if text.endswith("\n"):
        raise ValueError("CSV ends with a newline (FIRMS never does): answer cut")
    rows = list(csv.reader(io.StringIO(text)))
    header, data = rows[0], rows[1:]
    if header[-1] != "type":
        raise ValueError(f"Unexpected columns: {header}")
    bad = [i for i, row in enumerate(data, start=2)
           if len(row) != len(header) or "" in row or row[-1] not in {"0", "1", "2", "3"}]
    if bad:
        raise ValueError(f"{len(bad)} incomplete rows (first: line {bad[0]})")
    return len(data)


def download_request(req: dict, key: str, retries: int = 5) -> tuple[Path, int, bool]:
    """Download one request unless it is cached. Returns (path, rows, downloaded)."""
    path = csv_path(req)
    if path.exists():
        return path, -1, False
    area = ",".join(map(str, req["bbox"]))
    api_path = f"api/area/csv/{{key}}/{req['product']}/{area}/{req['days']}/{req['start']}"
    for attempt in range(1, retries + 1):
        try:
            text = firms_get(api_path, key)
            if "transaction" in text[:200].lower() and not text.startswith(HEADER_START):
                raise RuntimeError("transaction limit reached")
            rows = validate_csv(text)
            break
        except (RuntimeError, ValueError) as e:
            if attempt == retries:
                raise RuntimeError(f"{req['product']} {req['box']} {req['start']}: {e}") from None
            wait = 30 * 2 ** (attempt - 1)
            log.warning("%s %s %s: %s, retry %d in %d s",
                        req["product"], req["box"], req["start"], e, attempt, wait)
            time.sleep(wait)
            wait_for_quota(key)
    # Written to a temporary name and renamed: a file in the cache is always complete
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_text(text)
    tmp.rename(path)
    return path, rows, True


def download_firms(first: date, last: date) -> list[Path]:
    """Download (or reuse) every request between two days. Returns the CSV paths."""
    key = map_key()
    avail = availability(key)
    for product, (d0, d1) in sorted(avail.items()):
        log.info("Available %s: %s .. %s", product, d0, d1)
    plan = plan_requests(first, last, avail)
    products = pd.Series([r["product"] for r in plan]).value_counts().to_dict()
    log.info("%d requests for %s .. %s: %s", len(plan), first, last, products)

    paths, new_rows, n_new, t0 = [], 0, 0, time.time()
    for i, req in enumerate(plan, start=1):
        if not csv_path(req).exists() and n_new % 20 == 0:
            wait_for_quota(key)  # checked every 20 new requests (~200 transactions)
        path, rows, downloaded = download_request(req, key)
        paths.append(path)
        if downloaded:
            n_new += 1
            new_rows += rows
        if i % 25 == 0 or i == len(plan):
            mb = sum(p.stat().st_size for p in paths) / 1e6
            log.info("%d/%d requests (%d new, %d new rows), %.1f MB, %.0f min",
                     i, len(plan), n_new, new_rows, mb, (time.time() - t0) / 60)
    return paths


def build_hotspots(csv_dir: Path = config.FIRMS_CSV_DIR) -> Path:
    """Join every cached CSV into a GeoParquet partitioned by year (year=YYYY/).

    Rows and columns are kept as FIRMS sends them; `product` and `box` are added
    so that every hotspot can be traced back to its request.
    """
    files = sorted(csv_dir.glob("*/*/*.csv"))
    if not files:
        raise FileNotFoundError(f"No FIRMS CSVs in {csv_dir}")
    parts = []
    for f in files:
        text = f.read_text()
        validate_csv(text)  # also checks the cache was not damaged on disk
        df = pd.read_csv(io.StringIO(text), dtype=TEXT_COLUMNS)
        parts.append(df.assign(product=f.parts[-3], box=f.parts[-2]))
    df = pd.concat([p for p in parts if len(p)], ignore_index=True)
    points = gpd.points_from_xy(df["longitude"], df["latitude"], crs=config.CRS_STORAGE)
    hotspots = gpd.GeoDataFrame(df, geometry=points)

    mtimes = [datetime.fromtimestamp(f.stat().st_mtime, timezone.utc) for f in files]
    attrs = {"source_url": f"{config.FIRMS_URL}/api/area/csv",
             "products": sorted(hotspots["product"].unique().tolist()),
             "period": [config.FIRMS_FIRST_DAY, config.FIRMS_LAST_DAY],
             "bboxes": {k: list(v) for k, v in config.SPAIN_BBOXES.items()},
             "source_downloaded_from": min(mtimes).isoformat(timespec="seconds"),
             "source_downloaded_to": max(mtimes).isoformat(timespec="seconds"),
             "n_requests": len(files)}

    # Rebuilt from scratch every time, so a file of an old run never stays behind
    out = config.FIRMS_HOTSPOTS_DIR
    if out.exists():
        shutil.rmtree(out)
    years = hotspots["acq_date"].str[:4]
    for year, group in hotspots.groupby(years):
        part = out / f"year={year}" / "hotspots.parquet"
        part.parent.mkdir(parents=True)
        group = group.reset_index(drop=True)
        group.attrs.update(attrs)
        group.to_parquet(part)
        log.info("year=%s: %d hotspots, %.1f MB", year, len(group), part.stat().st_size / 1e6)
    size = sum(p.stat().st_size for p in out.rglob("*.parquet")) / 1e6
    log.info("Saved %d hotspots from %d CSVs (%.1f MB) to %s (%.1f MB)", len(hotspots),
             len(files), sum(f.stat().st_size for f in files) / 1e6, out, size)
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["download", "parquet"])
    parser.add_argument("--first", type=date.fromisoformat,
                        default=date.fromisoformat(config.FIRMS_FIRST_DAY))
    parser.add_argument("--last", type=date.fromisoformat,
                        default=date.fromisoformat(config.FIRMS_LAST_DAY))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.step == "download":
        download_firms(args.first, args.last)
    else:
        build_hotspots()
