"""The stages of the project, in execution order.

Common list for the two ways of running the pipeline: `run_pipeline.py` (one
command) and the orchestrated version. Each stage only calls functions of `src/`;
the data pass from one stage to the next as files, whose paths are in
`src/config.py`.

The imports are inside each stage on purpose: reading this list is then
immediate, and a stage only loads the libraries it needs.
"""

import logging
from datetime import date

from src import config

log = logging.getLogger(__name__)


def requirements() -> None:
    """Check what has to be set up by hand; report everything missing at once."""
    from src.ingest.firms import map_key
    from src.ingest.ign import check_boundaries_zip

    problems = []
    for check in (check_boundaries_zip, map_key):
        try:
            check()
        except (OSError, ValueError, RuntimeError) as e:
            problems.append(str(e))
    if problems:
        raise RuntimeError("Set this up first (README, 'Before the first run'):\n- "
                           + "\n- ".join(problems))


def boundaries() -> None:
    """IGN boundaries: country, communities, provinces and municipalities."""
    from src.ingest.ign import extract_boundaries
    extract_boundaries(config.BOUNDARIES_ZIP)


def effis() -> None:
    """EFFIS perimeters of Spain and its surroundings."""
    from src.ingest.effis import download_effis, extract_effis_spain
    extract_effis_spain(download_effis())


def firms() -> None:
    """FIRMS hotspots 2017-2025; the requests already on disk are reused."""
    from src.ingest.firms import build_hotspots, download_firms
    download_firms(date.fromisoformat(config.FIRMS_FIRST_DAY),
                   date.fromisoformat(config.FIRMS_LAST_DAY))
    build_hotspots()


def cadastres() -> None:
    """Cadastre zips of the municipalities near a fire; the ones on disk are reused."""
    from src.ingest.catastro import (cadastre_ine_table, check_zips, download_catastro,
                                     download_list, list_state_zips, plan_files)
    zips = list_state_zips()
    codes = cadastre_ine_table(zips)
    units = download_list(config.EFFIS_SPAIN_FILE, codes)
    checks = check_zips(download_catastro(units, codes, zips))
    # A missing or wrong zip is only logged there; here it would leave a
    # municipality without buildings and nobody would notice, so it stops
    n_planned = plan_files(units, codes, zips)["file"].nunique()
    n_bad = int((checks["problem"] != "").sum())
    if len(checks) < n_planned or n_bad:
        raise RuntimeError(f"Cadastre: {n_planned - len(checks)} zips not downloaded and "
                           f"{n_bad} with problems; run this stage again")


def overture() -> None:
    """Overture buildings, only a contrast in Navarre and the Basque Country."""
    from src.ingest.overture import extract_overture
    extract_overture(config.EFFIS_SPAIN_FILE)


def fires() -> None:
    """Fires over 30 ha in Spain, measured in their UTM zone."""
    from src.transform.fires import build_fires
    build_fires()


def hotspots() -> None:
    """Hotspots matched to the fires in space and time."""
    from src.transform.hotspots import build_hotspots
    build_hotspots()


def buildings() -> None:
    """Every cadastre in the common building model."""
    from src.transform.buildings import build_buildings
    build_buildings()


def exposure() -> None:
    """Buildings inside or within 100 m of each fire."""
    from src.exposure.exposure import build_exposure
    build_exposure()


def severity() -> None:
    """dNBR of the fires over 500 ha (those already computed are skipped), table and STAC."""
    from src.raster.severity import run_severity
    from src.raster.severity_table import build_fire_severity
    from src.raster.stac_catalog import build_catalog
    run_severity()
    build_fire_severity()  # stops if a large fire is missing
    build_catalog()


def results() -> None:
    """Final fires table, DuckDB database and aggregates by territory."""
    from src.storage.database import build_aggregates, build_database
    from src.storage.final_fires import build_final_fires
    build_final_fires()
    build_aggregates(build_database())


def publication() -> None:
    """GeoPackage read by the OGC API."""
    from src.storage.publication import build_publication
    build_publication()


STAGES = [requirements, boundaries, effis, firms, cadastres, overture, fires, hotspots,
          buildings, exposure, severity, results, publication]
