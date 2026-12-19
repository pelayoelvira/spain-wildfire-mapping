"""Extract: Cadastre INSPIRE buildings of the municipalities touched by fires.

State Cadastre: Atom feeds (top feed -> 52 territorial office feeds -> one zip
per municipality), each municipality in its own UTM CRS (Canaries EPSG:32628).
Its codes are mapped to INE codes with the official table of the Cadastre.
Provincial ("foral") cadastres of Navarre, Álava, Bizkaia and Gipuzkoa: their
own feeds, EPSG:4258 (Gipuzkoa EPSG:3042). Zips are kept as served.

The Asturias pilot mapped codes with a rule (INE = "33" + last 3 digits); the
official table gives the same 78 municipalities, so the rule was removed
(Git history, commit of step 2.3).

Run:
  pixi run python -m src.ingest.catastro list      # part A: code table and download list
  pixi run python -m src.ingest.catastro download  # part B: zips + index + check
  pixi run python -m src.ingest.catastro check     # check the zips of the index again
"""

import argparse
import logging
import time
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import requests

from src import config
from src.geo import area_ha, buffer_m, utm_epsg
from src.ingest.common import download_file, file_date

log = logging.getLogger(__name__)

ATOM = {"atom": "http://www.w3.org/2005/Atom"}


def read_feed(url: str) -> ET.Element:
    """Download an Atom feed and return its root element."""
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return ET.fromstring(r.content)


def state_feeds() -> tuple[dict[str, str], dict[str, str]]:
    """Feeds listed in the state Atom: {office: url} and {foral title: url}."""
    offices, foral = {}, {}
    for entry in read_feed(config.CATASTRO_BU_ATOM_URL).findall("atom:entry", ATOM):
        title = entry.find("atom:title", ATOM).text.strip()
        url = entry.find("atom:link", ATOM).get("href")
        if title.startswith("Territorial office"):
            offices[title.split()[2]] = url  # "Territorial office 33 Oviedo"
        else:
            foral[title] = url
    return offices, foral


def list_state_zips() -> Path:
    """Every municipality zip of the state Cadastre (one row per zip), saved as CSV."""
    offices, foral = state_feeds()
    log.info("%d territorial offices; foral feeds: %s", len(offices), list(foral))
    rows = []
    for office, feed in sorted(offices.items()):
        for entry in read_feed(feed).findall("atom:entry", ATOM):
            # title: " 33034-VALDES buildings"
            code, name = entry.find("atom:title", ATOM).text.strip().removesuffix(" buildings").split("-", 1)
            crs = entry.find("atom:category", ATOM).get("term").rsplit("/", 1)[-1]
            rows.append({"office": office, "cadastre_code": code.strip(), "name": name.strip(),
                         "crs": f"EPSG:{crs}", "url": entry.find("atom:link", ATOM).get("href")})
    zips = pd.DataFrame(rows)
    if zips["cadastre_code"].duplicated().any():
        raise ValueError("Duplicated Cadastre codes in the state Atom")
    out = config.CATASTRO_STATE_ZIPS_FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    zips.to_csv(out, index=False)
    log.info("%d zips in %d offices -> %s (%s)", len(zips), len(offices), out,
             zips["crs"].value_counts().to_dict())
    return out


def official_codes(province: str) -> pd.DataFrame:
    """Cadastre and INE codes of the municipalities of one province (official service)."""
    params = {"CodigoProvincia": int(province), "CodigoMunicipio": "", "CodigoMunicipioIne": ""}
    r = requests.get(config.CATASTRO_CODES_URL, params=params, timeout=60)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = {"c": "http://www.catastro.meh.es/"}

    def get(muni: ET.Element, tag: str, width: int) -> str:
        return muni.find(f".//c:{tag}", ns).text.zfill(width)

    return pd.DataFrame([{"cadastre_code": get(m, "cd", 2) + get(m, "cmc", 3),
                          "ine_code": get(m, "cp", 2) + get(m, "cm", 3),
                          "official_name": m.find(".//c:nm", ns).text}
                         for m in root.findall(".//c:muni", ns)])


def cadastre_ine_table(state_zips: Path) -> Path:
    """Official Cadastre -> INE table for every province of the state Cadastre, as CSV.

    The few codes the service maps to an INE code that no longer exists (merged
    municipalities) are corrected with CATASTRO_TO_INE_EXCEPTIONS.
    """
    zips = pd.read_csv(state_zips, dtype=str)
    provinces = sorted(zips["office"].replace(config.CATASTRO_OFFICE_PROVINCE).unique())
    codes = pd.concat([official_codes(p) for p in provinces], ignore_index=True)
    codes["source"] = "official"
    # Exceptions replace the official row, or add it if the service has none
    exceptions = pd.DataFrame({"cadastre_code": list(config.CATASTRO_TO_INE_EXCEPTIONS),
                               "ine_code": list(config.CATASTRO_TO_INE_EXCEPTIONS.values()),
                               "source": "exception"})
    codes = pd.concat([codes[~codes["cadastre_code"].isin(exceptions["cadastre_code"])], exceptions],
                      ignore_index=True)

    missing = set(zips["cadastre_code"]) - set(codes["cadastre_code"])
    if missing or codes["cadastre_code"].duplicated().any():
        raise ValueError(f"Cadastre codes without INE code: {sorted(missing)}")
    out = config.CATASTRO_CODES_FILE
    codes.sort_values("cadastre_code").to_csv(out, index=False)
    log.info("%d codes from %d provinces (%d exceptions) -> %s", len(codes), len(provinces),
             len(exceptions), out)
    return out


def download_list(effis_file: Path, codes_file: Path) -> Path:
    """Municipalities to download: those touched by a fire of the period + 100 m.

    Fires = EFFIS perimeters of 2017-2025 larger than 30 ha (whole perimeter)
    that touch Spain, each buffered in its own UTM zone. This is a first cut,
    wider than the inventory of Phase 3 (no 6.25 ha filter), so the download does
    not depend on the finer criteria. Saved as CSV, one row per municipality.
    """
    fires = gpd.read_parquet(effis_file)
    year = pd.to_datetime(fires["FIREDATE"], format="mixed").dt.year
    fires = fires[year.between(config.YEAR_START, config.YEAR_END)].copy()
    epsg = utm_epsg(fires)
    fires = fires[area_ha(fires, epsg) > config.MIN_FIRE_AREA_HA]
    epsg = epsg[fires.index]

    level = lambda name: gpd.read_parquet(config.BOUNDARIES_DIR / f"{name}.parquet").to_crs(fires.crs)
    spain = level("country")
    fires = fires[fires.intersects(spain.geometry.iloc[0])]
    zones = gpd.GeoDataFrame({"fire": fires["id"], "area_ha": area_ha(fires, epsg[fires.index])},
                             geometry=buffer_m(fires, config.EXPOSURE_BUFFER_M, epsg[fires.index]))

    munis = level("municipality")
    munis["geometry"] = munis.make_valid()  # 5 invalid in the source, fixed only in memory
    munis["ine_code"] = munis["nationalCode"].astype(str).str.zfill(11).str[6:]
    hits = gpd.sjoin(munis[["ine_code", "text", "geometry"]], zones, predicate="intersects")
    out = (hits.groupby(["ine_code", "text"], as_index=False)
           .agg(n_fires=("fire", "nunique"), max_fire_ha=("area_ha", "max"))
           .rename(columns={"text": "name"}))
    out["max_fire_ha"] = out["max_fire_ha"].round(1)

    # Kind of unit (INE province 53 = shared land, 54 = unassigned) and cadastre
    province = out["ine_code"].str[:2]
    out["kind"] = province.map({"53": "shared", "54": "unassigned"}).fillna("municipality")
    state_ine = set(pd.read_csv(codes_file, dtype=str)["ine_code"])
    out["cadastre"] = province.map(config.CATASTRO_FORAL_PROVINCES)
    out.loc[out["cadastre"].isna() & out["ine_code"].isin(state_ine), "cadastre"] = "state"
    out["cadastre"] = out["cadastre"].fillna("none")

    path = config.CATASTRO_DOWNLOAD_LIST
    out.to_csv(path, index=False)
    log.info("%d fires -> %d units to download -> %s (%s)", len(fires), len(out), path,
             out.groupby(["kind", "cadastre"]).size().to_dict())
    return path


def download_zip(url: str, dest: Path) -> Path:
    """Download a zip and check it really is one.

    The Cadastre server answers HTTP 200 with an HTML page for missing files,
    so a successful request is not enough.
    """
    download_file(url, dest)
    if not zipfile.is_zipfile(dest):
        dest.unlink()
        raise ValueError(f"Not a zip file: {url}")
    return dest


def plan_files(list_file: Path, codes_file: Path, zips_file: Path) -> pd.DataFrame:
    """One row per zip to download: INE code, cadastre, CRS expected, URL, local file."""
    units = pd.read_csv(list_file, dtype={"ine_code": str})
    codes = pd.read_csv(codes_file, dtype=str)[["cadastre_code", "ine_code"]]
    zips = pd.read_csv(zips_file, dtype=str)

    state = units[units["cadastre"] == "state"][["ine_code", "name", "cadastre"]]
    state = state.merge(codes, on="ine_code").merge(zips[["cadastre_code", "crs", "url"]],
                                                    on="cadastre_code")
    state["folder"] = str(config.CATASTRO_DIR)

    foral = units[units["cadastre"].isin(config.CATASTRO_FORAL_URLS)][["ine_code", "name", "cadastre"]].copy()
    foral["url"] = [config.CATASTRO_FORAL_URLS[c].format(n=int(ine[2:]))
                    for c, ine in zip(foral["cadastre"], foral["ine_code"])]
    foral["crs"] = foral["cadastre"].map(config.CATASTRO_FORAL_CRS)
    foral["folder"] = str(config.CATASTRO_FORAL_DIR)

    files = pd.concat([state, foral], ignore_index=True)
    files["file"] = [str(Path(f) / Path(u).name) for f, u in zip(files["folder"], files["url"])]
    return files.drop(columns="folder")


def download_catastro(list_file: Path, codes_file: Path, zips_file: Path,
                      retries: int = 3) -> Path:
    """Download (or reuse) every zip of the download list and write the index table.

    A zip already on disk is reused (it is only renamed into place once
    complete), so a cut run resumes. A zip that keeps failing is logged and
    left out; the run goes on and the failures are listed at the end.
    Returns the path of the index table (CSV, one row per municipality and zip).
    """
    files = plan_files(list_file, codes_file, zips_file)
    unique = files.drop_duplicates("file")  # Álava and Gipuzkoa: one zip, many municipalities
    log.info("%d units -> %d zips to download or reuse", len(files), len(unique))

    failed, t0 = [], time.time()
    for i, row in enumerate(unique.itertuples(), start=1):
        dest = Path(row.file)
        for attempt in range(1, retries + 1):
            try:
                download_zip(row.url, dest)
                break
            except (requests.RequestException, OSError, ValueError) as e:
                if attempt == retries:
                    log.error("%s %s failed: %s", row.ine_code, row.name, e)
                    failed.append(row.file)
                else:
                    time.sleep(30 * attempt)
        if i % 50 == 0 or i == len(unique):
            done = [Path(f) for f in unique["file"][:i] if Path(f).exists()]
            log.info("%d/%d zips, %.0f MB, %.0f min", i, len(unique),
                     sum(p.stat().st_size for p in done) / 1e6, (time.time() - t0) / 60)

    ok = files[~files["file"].isin(failed)].copy()
    ok["bytes"] = [Path(f).stat().st_size for f in ok["file"]]
    ok["downloaded_at"] = [file_date(Path(f)) for f in ok["file"]]
    ok["file"] = [Path(f).relative_to(config.ROOT_DIR).as_posix() for f in ok["file"]]
    out = config.CATASTRO_INDEX_FILE
    ok.to_csv(out, index=False)
    log.info("Index of %d units / %d zips (%.0f MB) -> %s; %d failed: %s", len(ok),
             ok["file"].nunique(), ok.drop_duplicates("file")["bytes"].sum() / 1e6, out,
             len(failed), failed)
    return out


def check_zips(index_file: Path) -> pd.DataFrame:
    """Check every zip of the index: a Building layer in a GML, with the expected CRS."""
    index = pd.read_csv(index_file, dtype={"ine_code": str, "cadastre_code": str})
    rows = []
    for row in index.drop_duplicates("file").itertuples():
        path = config.ROOT_DIR / row.file
        with zipfile.ZipFile(path) as z:
            gmls = [n for n in z.namelist() if n.lower().endswith(".gml")
                    and "buildingpart" not in n.lower() and "otherconstruction" not in n.lower()
                    and not n.endswith("BUO.gml")]
        problem = "no building GML" if not gmls else ""
        for gml in gmls:
            info = pyogrio.read_info(f"/vsizip/{path}/{gml}", layer="Building")
            if info["crs"] != row.crs:
                problem = f"{gml}: CRS {info['crs']}, expected {row.crs}"
        rows.append({"file": row.file, "cadastre": row.cadastre, "gml_files": len(gmls),
                     "problem": problem})
    checks = pd.DataFrame(rows)
    bad = checks[checks["problem"] != ""]
    log.info("Checked %d zips: %d with problems %s", len(checks), len(bad),
             bad[["file", "problem"]].to_dict("records"))
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["list", "download", "check"])
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.step == "list":
        # Part A: index of the state zips, official code table and download list
        zips = list_state_zips()
        codes = cadastre_ine_table(zips)
        download_list(config.EFFIS_SPAIN_FILE, codes)
    else:
        if args.step == "download":
            download_catastro(config.CATASTRO_DOWNLOAD_LIST, config.CATASTRO_CODES_FILE,
                              config.CATASTRO_STATE_ZIPS_FILE)
        check_zips(config.CATASTRO_INDEX_FILE)
