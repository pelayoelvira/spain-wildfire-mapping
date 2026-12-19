"""Extract: administrative boundaries from the IGN.

- Spain: official zip of the CNIG, downloaded by hand, checked and saved as
  one GeoParquet per level (country, community, province, municipality).

The Asturias pilot read the municipalities from the IGN OGC API Features
(commit 30ff5b6); that code was removed when Spain moved to the CNIG zip and
stays in the Git history as plan B.

Run (checks the zip of Spain and extracts it): pixi run python -m src.ingest.ign
"""

import hashlib
import logging
import zipfile
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import pyogrio

from src import config

log = logging.getLogger(__name__)


def sha256_of(path: Path) -> str:
    """SHA-256 fingerprint of a file (identifies the exact version of a download)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_boundaries_zip() -> Path:
    """Check that the boundaries zip of the CNIG is in place, complete and as expected.

    Returns the path of the zip.
    """
    path = config.BOUNDARIES_ZIP
    if not path.exists():
        raise FileNotFoundError(
            f"Boundaries zip not found. Download it with a browser from\n"
            f"  {config.BOUNDARIES_URL}\nand save it, without extracting it, as\n  {path}")

    # A half-finished copy has no valid zip index, or has files with a wrong CRC
    if not zipfile.is_zipfile(path):
        raise ValueError(f"{path} is not a complete zip: copy or download it again")
    with zipfile.ZipFile(path) as z:
        damaged = z.testzip()
        missing = set(config.BOUNDARIES_LAYERS.values()) - set(z.namelist())
    if damaged:
        raise ValueError(f"{path}: {damaged} is damaged, download the zip again")
    if missing:
        raise ValueError(f"{path}: missing files {sorted(missing)}")

    for level, gml in config.BOUNDARIES_LAYERS.items():
        info = pyogrio.read_info(f"/vsizip/{path}/{gml}", force_feature_count=True)
        if info["crs"] != config.BOUNDARIES_CRS:
            raise ValueError(f"{gml}: CRS is {info['crs']}, expected {config.BOUNDARIES_CRS}")
        log.info("%s: %d units, %s", level, info["features"], info["crs"])

    if sha256_of(path) != config.BOUNDARIES_SHA256:
        log.warning("The zip is not the version used in the project (updated by the IGN?)")
    else:
        log.info("Boundaries zip OK, same version as in the project")
    return path


def extract_boundaries(zip_path: Path) -> dict[str, Path]:
    """Save each administrative level of the CNIG zip as GeoParquet, untouched.

    All fields and geometries are kept as they come (EPSG:4258, `nationalCode`
    as read by GDAL, invalid geometries not repaired). Returns {level: path of its GeoParquet file}.
    """
    sha256 = sha256_of(zip_path)
    with zipfile.ZipFile(zip_path) as z:
        dates = {i.filename: datetime(*i.date_time).date().isoformat() for i in z.infolist()}

    config.BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)
    out_files = {}
    for level, gml in config.BOUNDARIES_LAYERS.items():
        units = gpd.read_file(f"/vsizip/{zip_path}/{gml}", engine="pyogrio")
        # Provenance in the GeoParquet metadata. The data date comes from the
        # files inside the zip: the zip itself was copied by hand, so its own
        # date is the date of the copy, not of the data.
        units.attrs.update({
            "source_url": config.BOUNDARIES_URL,
            "source_file": gml,
            "source_sha256": sha256,
            "source_data_date": dates[gml],
        })
        out = config.BOUNDARIES_DIR / f"{level}.parquet"
        units.to_parquet(out)
        log.info("%s: %d units, %d invalid geometries kept -> %s (%.1f MB)", level,
                 len(units), (~units.is_valid).sum(), out, out.stat().st_size / 1e6)
        out_files[level] = out
    return out_files


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    extract_boundaries(check_boundaries_zip())
