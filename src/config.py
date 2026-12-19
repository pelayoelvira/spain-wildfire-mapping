"""Project-wide parameters.

Every threshold, CRS, path and URL used by the pipeline lives here, so that
changing a criterion (e.g. the 100 m exposure buffer) means editing one line.
"""

from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
# Project root = parent of src/. Resolved from this file, so scripts work
# regardless of the current working directory.
ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"  # downloads, untouched
INTERIM_DIR = DATA_DIR / "interim"  # cleaned intermediate files
PROCESSED_DIR = DATA_DIR / "processed"  # final tables, rasters, publication layers

# EFFIS: full European archive (zip) and the bbox subsets extracted from it
EFFIS_ZIP = RAW_DIR / "effis" / "effis_layer.zip"
EFFIS_SHP_IN_ZIP = "effis_layer/modis.ba.poly.shp"
EFFIS_SPAIN_FILE = RAW_DIR / "effis" / "effis_spain_bbox.parquet"
EFFIS_ASTURIAS_FILE = RAW_DIR / "effis" / "effis_asturias_bbox.parquet"  # pilot

# IGN municipal boundaries of Asturias, as served by the OGC API (CRS84)
IGN_MUNICIPALITIES_FILE = RAW_DIR / "ign" / "municipalities_asturias.parquet"

# Administrative boundaries of Spain (country, communities, provinces, municipalities):
# official zip of the CNIG, downloaded by hand (see README, "Manual download")
BOUNDARIES_ZIP = RAW_DIR / "ign" / "lineas_limite_gml.zip"

# Cadastre buildings: one zip per municipality + an index table (codes, CRS, files)
CATASTRO_DIR = RAW_DIR / "catastro"
CATASTRO_INDEX_FILE = CATASTRO_DIR / "municipalities_index.csv"

# ---------------------------------------------------------------------------
# Coordinate reference systems
# ---------------------------------------------------------------------------
# Course rule: geographic CRS to store/exchange, projected CRS to measure.
CRS_STORAGE = "EPSG:4326"  # WGS84 lon/lat, also what OGC API (CRS84) serves
CRS_METRIC = "EPSG:25830"  # ETRS89 / UTM 30N: metres, for areas, buffers, distances

# Bounding box of Asturias in EPSG:4326 (lon_min, lat_min, lon_max, lat_max),
# with a small margin. Used only as a coarse pre-filter (downloads, STAC
# searches); the exact filter is done with the municipal boundaries.
ASTURIAS_BBOX = (-7.25, 42.85, -4.45, 43.70)

# Boxes of Spain in EPSG:4326, same order. Two boxes instead of one because a
# single box from the Canaries to Catalonia would also take in most of Morocco.
# They are only a first cut (Portugal, France and North Africa still get in);
# the exact selection is done in Phase 3 with the IGN boundary of Spain.
SPAIN_BBOXES = {
    "mainland": (-9.5, 35.1, 4.5, 43.9),  # peninsula, Balearics, Ceuta, Melilla
    "canaries": (-18.3, 27.5, -13.3, 29.5),
}
ASTURIAS_PROVINCE_CODE = "33"  # INE province code, prefix of municipality codes

# ---------------------------------------------------------------------------
# Study criteria (see README / defense)
# ---------------------------------------------------------------------------
YEAR_START = 2017  # first full year of Sentinel-2 A+B coverage
YEAR_END = 2025
# Size thresholds apply to the whole EFFIS perimeter (also the part outside
# Asturias): a large fire is a physical event, regardless of borders. Areas
# reported per municipality and the dNBR use only the part inside Asturias.
MIN_FIRE_AREA_HA = 30  # EFFIS mapping threshold: inventory
LARGE_FIRE_AREA_HA = 500  # official large wildfire (GIF): severity analysis
EXPOSURE_BUFFER_M = 100  # wildland-urban interface strip around the perimeter

# ---------------------------------------------------------------------------
# Data sources
# ---------------------------------------------------------------------------
EFFIS_URL = (
    "https://forest-fire.emergency.copernicus.eu/downloads/"
    "data.request.form/effis_layer.zip"
)
IGN_OGC_API_URL = "https://api-features.ign.es/"
IGN_COLLECTION = "administrativeunit"
# Filters applied by the server: NUTS3 code of Asturias and municipal level only
IGN_ASTURIAS_FILTER = {"codnut3": "ES120", "nationallevelname": "Municipio"}
IGN_PAGE_LIMIT = 50  # features per request; the rest is fetched through "next" links
ASTURIAS_N_MUNICIPALITIES = 78  # used to check the download is complete
# Boundaries zip, listed in the IGN Atom service. The server rejects automatic
# downloads, so it is saved from a browser and checked by src.ingest.ign
BOUNDARIES_URL = (
    "https://centrodedescargas.cnig.es/CentroDescargas/documentos/atom/au/"
    "lineas_limite_gml.zip"
)
# Version used in the project (files dated 2026-12-09). The IGN updates the zip: a
# different hash is only a warning
BOUNDARIES_SHA256 = "aefe8b246f733b716f26a5424917db6ad546f17899d71895bb022c6b74a0ff5e"
BOUNDARIES_CRS = "EPSG:4258"  # ETRS89 lon/lat
BOUNDARIES_LAYERS = {  # level -> GML file inside the zip
    "country": "au_AdministrativeUnit_1stOrder0.gml",
    "community": "au_AdministrativeUnit_2ndOrder0.gml",
    "province": "au_AdministrativeUnit_3rdOrder0.gml",
    "municipality": "au_AdministrativeUnit_4thOrder0.gml",
}
CATASTRO_BU_ATOM_URL = (
    "https://www.catastro.hacienda.gob.es/INSPIRE/buildings/ES.SDGC.BU.atom.xml"
)
# Asturias is split between two Cadastre territorial offices: 33 Oviedo, 52 Gijón
CATASTRO_OFFICES = ("33", "52")
# Cadastre code -> INE code: "33" + last 3 digits (checked against IGN names),
# except Oviedo, which the Cadastre codes as 33900
CATASTRO_TO_INE_EXCEPTIONS = {"33900": "33044"}
STAC_URL = "https://earth-search.aws.element84.com/v1"
# NASA FIRMS (active fires). The free key is read from .env (FIRMS_MAP_KEY), never
# written here. The key is part of the request URL: do not log or print URLs.
FIRMS_URL = "https://firms.modaps.eosdis.nasa.gov"

# ---------------------------------------------------------------------------
# Sentinel-2 severity (dNBR) parameters
# ---------------------------------------------------------------------------
# Collection 1 L2A: reprocessed, consistent archive. Reflectance scale/offset
# must be read from each item's raster:bands metadata (offset can be -0.1
# for processing baseline >= 04.00), not hard-coded.
STAC_COLLECTION = "sentinel-2-c1-l2a"
S2_RESOLUTION_M = 20  # native resolution of B8A and B12, no resampling needed
# Earth Search asset names: B8A = narrow NIR, B12 = SWIR2, SCL = scene classes.
S2_BANDS = {"nir": "nir08", "swir2": "swir22", "scl": "scl"}

# Scene selection. eo:cloud_cover refers to the whole 110 km tile and is not
# reliable over a fire (Valdés 2023: a tile with 37 % cloud had 0 % valid pixels
# over the fire, one with 24 % had 97 %). It is only a loose pre-filter to skip
# fully clouded tiles; dates are chosen by the share of valid SCL pixels inside
# the fire bbox.
MAX_CLOUD_COVER = 90  # %, eo:cloud_cover of the tile (loose pre-filter)
MIN_VALID_FRACTION = 0.5  # share of valid SCL pixels in the fire bbox to use a date
# SCL classes kept as valid pixels: 2 dark area, 4 vegetation, 5 bare soil, 6 water.
# Dropped: 0 no data, 1 saturated, 3 cloud shadow, 7 unclassified, 8-9 cloud,
# 10 cirrus, 11 snow.
# - 2 is kept because charred ground gets labelled as "dark": in the Valdés 2023
#   fire, 15 % of the burnt area was class 2 on the first clear post-fire date
#   (0 % outside the perimeter). Masking it would remove the most burnt pixels.
# - 11 is dropped because snow has a high NBR: snow in the pre-fire image would
#   give a high dNBR and a false "high severity" pixel.
SCL_VALID_CLASSES = [2, 4, 5, 6]

# Time windows for the median composites, in days relative to the fire date
# (EFFIS start date). Pre: the weeks just before the fire. Post: skip the first
# days (fire may still be active, smoke) and cover the following weeks, before
# vegetation regrowth hides the burn. Checked on Valdés 2023: 5 usable dates in
# each window.
PRE_FIRE_WINDOW_DAYS = (-60, -1)
POST_FIRE_WINDOW_DAYS = (10, 70)

# USGS dNBR severity classes (lower bounds). np.digitize with DNBR_BINS gives
# 0 = unburnt, 1 = low, 2 = moderate-low, 3 = moderate-high, 4 = high.
# Source: Key, C.H. & Benson, N.C. (2006).
DNBR_BINS = [0.10, 0.27, 0.44, 0.66]
DNBR_CLASS_NAMES = ["unburnt", "low", "moderate-low", "moderate-high", "high"]

# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------
# Fire perimeter style on imagery: cyan line with a black halo
# (matplotlib.patheffects), readable over both green vegetation and red burns.
PERIMETER_COLOR = "cyan"
PERIMETER_WIDTH = 1.8
PERIMETER_HALO_COLOR = "black"
PERIMETER_HALO_WIDTH = 3.5  # total stroke width of the halo, drawn under the line
