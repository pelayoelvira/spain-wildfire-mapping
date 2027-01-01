"""Project-wide parameters.

Every threshold, CRS, path and URL used by the pipeline lives here, so that
changing a criterion (e.g. the 100 m exposure buffer) means editing one line.
"""

from datetime import date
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

# Administrative boundaries of Spain (country, communities, provinces, municipalities):
# official zip of the CNIG, downloaded by hand (see README, "Manual download")
BOUNDARIES_ZIP = RAW_DIR / "ign" / "lineas_limite_gml.zip"
# One GeoParquet per level (country, community, province, municipality), untouched
BOUNDARIES_DIR = RAW_DIR / "ign" / "boundaries"

# Cadastre buildings: one zip per municipality + an index table (codes, CRS, files)
CATASTRO_DIR = RAW_DIR / "catastro"
CATASTRO_INDEX_FILE = CATASTRO_DIR / "municipalities_index.csv"
CATASTRO_CODES_FILE = CATASTRO_DIR / "cadastre_ine_codes.csv"  # official code table
CATASTRO_STATE_ZIPS_FILE = CATASTRO_DIR / "state_zips.csv"  # every zip in the state Atom
CATASTRO_DOWNLOAD_LIST = CATASTRO_DIR / "download_list.csv"  # municipalities to download
CATASTRO_FORAL_DIR = RAW_DIR / "catastro_foral"  # Navarre, Álava, Bizkaia, Gipuzkoa

# Harmonised tables of Phase 3 (common data model), in data/interim/.
# data/processed/ is kept for results (exposure, severity, aggregates, final fires).
FIRES_DIR = INTERIM_DIR / "fires"  # GeoParquet partitioned by year (year=YYYY/)
FIRE_MUNICIPALITY_FILE = INTERIM_DIR / "fire_municipality.parquet"  # fire x unit, ha
HOTSPOTS_DIR = INTERIM_DIR / "hotspots"  # GeoParquet partitioned by year (year=YYYY/)
FIRE_FIRMS_FILE = INTERIM_DIR / "fire_firms.parquet"  # FIRMS summary, one row per fire
# Buildings have no year: partitioned by province (province=XX/), the unit exposure reads
BUILDINGS_DIR = INTERIM_DIR / "buildings"
BUILDINGS_OVERTURE_FILE = INTERIM_DIR / "buildings_overture.parquet"  # contrast only

# DuckDB database: views over the GeoParquet files (no copy of the data)
DATABASE_FILE = DATA_DIR / "wildfires.duckdb"
FINAL_FIRES_DIR = PROCESSED_DIR / "fires"  # final table: one row per fire, all sources (Phase 4.4)
AGGREGATES_DIR = PROCESSED_DIR / "aggregates"  # one row = one spatial unit (GeoParquet + CSV)
EXPOSURE_DIR = PROCESSED_DIR / "exposure"  # buildings exposed per fire (Phase 5)
SEVERITY_DIR = PROCESSED_DIR / "severity"  # dNBR raster + statistics per large fire (Phase 4)

# ---------------------------------------------------------------------------
# Coordinate reference systems
# ---------------------------------------------------------------------------
# Course rule: geographic CRS to store/exchange, projected CRS to measure.
CRS_STORAGE = "EPSG:4326"  # WGS84 lon/lat, also what OGC API (CRS84) serves
CRS_METRIC = "EPSG:25830"  # ETRS89 / UTM 30N: metres, for areas, buffers, distances
# Measuring CRS of each fire: its own UTM zone (ETRS89; REGCAN95 in the Canaries),
# chosen by the longitude of a point inside the perimeter (see src/geo.py)
UTM_ZONES = (  # (western longitude limit, EPSG), from west to east
    (-12.0, 4083),  # west of -12: Canaries, REGCAN95 / UTM 28N
    (-6.0, 25829),  # ETRS89 / UTM 29N
    (0.0, 25830),  # ETRS89 / UTM 30N
)
UTM_EAST = 25831  # east of 0: ETRS89 / UTM 31N
# Area of whole regions (communities): one equal-area projection for all of them,
# since a community can span two UTM zones (ETRS89 / LAEA Europe)
CRS_EQUAL_AREA = "EPSG:3035"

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
# Spain): a large fire is a physical event, regardless of borders. Hectares
# added up per municipality, province, community and for Spain, and the dNBR,
# use only the part inside Spain.
MIN_FIRE_AREA_HA = 30  # EFFIS mapping threshold: inventory
LARGE_FIRE_AREA_HA = 500  # official large wildfire (GIF): severity analysis
# One MODIS 250 m pixel. A perimeter needs at least this much inside Spain to be
# in the inventory (below it, the overlap cannot be told apart from the position
# error of the perimeter and of the boundary), and more than this much outside
# to be cross-border (avoids coastline and border slivers)
MIN_SPAIN_AREA_HA = 6.25
CROSS_BORDER_TOLERANCE_HA = 6.25
EXPOSURE_BUFFER_M = 100  # wildland-urban interface strip around the perimeter
EXPOSURE_BUFFER_QUAD_SEGS = 64  # segments per quarter circle of the strip (default 16): smoother arcs
# FIRMS -> EFFIS matching (decided 2026-12-16, evidence in notebook 05): a hotspot
# belongs to the nearest perimeter at <= one VIIRS pixel whose dates, widened
# asymmetrically (fires are dated late more often than early), include its UTC day
MATCH_MAX_DISTANCE_M = 375  # nominal VIIRS I-band pixel
MATCH_DAYS_BEFORE = 1  # days before the EFFIS start date
MATCH_DAYS_AFTER = 5  # days after the EFFIS end date
AMBIGUOUS_GAP_M = 187.5  # half a pixel: the two nearest perimeters cannot be told apart
FIRMS_STATIC_TYPE = 2  # FIRMS `type` of static land sources (industry): dropped
DETECTION_DURATION_PERCENTILES = (5, 95)  # robust detection duration ignores isolated hotspots

# ---------------------------------------------------------------------------
# Data sources
# ---------------------------------------------------------------------------
EFFIS_URL = (
    "https://forest-fire.emergency.copernicus.eu/downloads/"
    "data.request.form/effis_layer.zip"
)
# IGN OGC API Features: plan B for the boundaries, used only by notebook 04
# (communities of Spain, exploration). The pipeline reads the CNIG zip.
IGN_OGC_API_URL = "https://api-features.ign.es/"
IGN_COLLECTION = "administrativeunit"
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
# Cadastre code -> INE code where the official table (below) is not enough:
# municipalities merged after the Cadastre split them (Oza-Cesuras 2013,
# Cerdedo-Cotobade 2016: two zips each) and the shared land of Campoo y
# Cabuérniga, which the IGN codes as 53072 (shared territory)
CATASTRO_TO_INE_EXCEPTIONS = {
    "15026": "15902", "15064": "15902",  # Cesuras, Oza dos Ríos -> Oza-Cesuras
    "36011": "36902", "36012": "36902",  # Cerdedo, Cotobade -> Cerdedo-Cotobade
    "39103": "53072",  # Comunidad de Campoo y Cabuérniga (not in the official table)
}
# Official Cadastre <-> INE code table, one request per province
CATASTRO_CODES_URL = (
    "https://ovc.catastro.meh.es/ovcservweb/OVCSWLocalizacionRC/"
    "OVCCallejeroCodigos.asmx/ConsultaMunicipioCodigos"
)
# Territorial offices that are not a province: Cartagena, Gijón, Jerez, Vigo,
# Ceuta, Melilla -> province whose codes they use
CATASTRO_OFFICE_PROVINCE = {"51": "30", "52": "33", "53": "11", "54": "36", "55": "51", "56": "52"}
# Provincial ("foral") cadastres: not in the state Cadastre, their own feeds
CATASTRO_FORAL_PROVINCES = {"01": "alava", "20": "gipuzkoa", "31": "navarre", "48": "bizkaia"}
# Their buildings zips (links in their Atom feeds, checked in notebook 06):
# Navarre and Bizkaia one zip per municipality ({n} = last 3 digits of INE),
# Álava (one GML per municipality inside) and Gipuzkoa one zip for the territory
CATASTRO_FORAL_URLS = {
    "navarre": ("https://filescartografia.navarra.es/2_CARTOGRAFIA_TEMATICA/2_7_CATASTRO/"
                "2_7_3_INSPIRE_ATOM/2_7_3_2_BU/files/BU_Navarra_{n}.gml.zip"),
    "bizkaia": "https://apli.bizkaia.eus/apps/Danok/INSPIRE/ES.BFA.BU.{n:03d}.zip",
    "alava": "https://geo.araba.eus/deskargak/INSPIRE/BU/GML/4258/BU_4258_GML.zip",
    "gipuzkoa": "https://b5m.gipuzkoa.eus/inspire/download/GML/ES.GFA.BU.zip",
}
CATASTRO_FORAL_CRS = {"navarre": "EPSG:4258", "bizkaia": "EPSG:4258",
                      "alava": "EPSG:4258", "gipuzkoa": "EPSG:3042"}
STAC_URL = "https://earth-search.aws.element84.com/v1"
# Overture Maps buildings (contrast source in Navarre and the Basque Country):
# cloud GeoParquet on S3, read in place with DuckDB. The release is fixed so that the
# contrast figures can be reproduced, but only the last two stay online: when it is
# gone, the latest one is used and those figures may change a little.
OVERTURE_RELEASE = "2026-12-16.0"
OVERTURE_STAC_URL = "https://stac.overturemaps.org/catalog.json"
OVERTURE_BUILDINGS_S3 = "s3://overturemaps-us-west-2/release/{release}/theme=buildings/type=building/*"
OVERTURE_S3_REGION = "us-west-2"
OVERTURE_PROVINCES = ("01", "20", "31", "48")  # Álava, Gipuzkoa, Navarre, Bizkaia
OVERTURE_DIR = RAW_DIR / "overture"
# NASA FIRMS (active fires). The free key is read from .env (FIRMS_MAP_KEY), never
# written here. The key is part of the request URL: do not log or print URLs.
FIRMS_URL = "https://firms.modaps.eosdis.nasa.gov"
FIRMS_SATELLITES = ("VIIRS_SNPP", "VIIRS_NOAA20", "VIIRS_NOAA21")  # + "_SP" / "_NRT"
# Period downloaded: 2017-2025 plus the margins of the matching rule (1 day
# before the start of a fire, 5 days after its end), rounded up to January 2026
FIRMS_FIRST_DAY = "2016-12-31"
FIRMS_LAST_DAY = "2026-01-31"
FIRMS_DAYS_PER_REQUEST = 5  # maximum allowed by the API
FIRMS_TRANSACTION_LIMIT = 5000  # per 10 minutes and key
FIRMS_TRANSACTION_MARGIN = 500  # wait when the key gets this close to the limit
FIRMS_DIR = RAW_DIR / "firms"
FIRMS_CSV_DIR = FIRMS_DIR / "csv"  # one CSV per request (cache)
FIRMS_HOTSPOTS_DIR = FIRMS_DIR / "hotspots"  # GeoParquet partitioned by year

# ---------------------------------------------------------------------------
# Sentinel-2 severity (dNBR) parameters
# ---------------------------------------------------------------------------
# Collection 1 L2A, used in the pilot (notebook 02).
STAC_COLLECTION = "sentinel-2-c1-l2a"
# Earth Search has almost no Collection 1 scenes for 2017 and 2022 (123 of the 290
# large fires cannot use it), so severity uses the older L2A archive for every fire:
# one single source. Scale and offset are read from the metadata of each scene.
SEVERITY_COLLECTION = "sentinel-2-l2a"
# From this day on its pixels always include the reflectance offset, even if the metadata
# of some scenes say they do not (checked with overlapping tiles, dark pixels and c1).
S2_OFFSET_APPLIED_FROM = date(2022, 2, 28)
# Safety check of each scene (whole tile, SWIR2). Right scenes tested: minimum <= 0.06;
# scenes with the offset still in the pixels: >= 0.099.
MAX_NEGATIVE_FRACTION = 0.001
MAX_DARKEST_REFLECTANCE = 0.09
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

# Time windows for the median composites, in days. Pre: counted from the start of
# the fire (the earlier of the EFFIS start and the first FIRMS detection). Post:
# counted from its end (the later of the EFFIS end and the last detection), so no
# image of a fire that is still growing gets in. The first days are skipped (smoke)
# and the window ends before vegetation regrowth hides the burn.
PRE_FIRE_WINDOW_DAYS = (-60, -1)
POST_FIRE_WINDOW_DAYS = (10, 70)

# USGS dNBR severity classes (lower bounds). np.digitize with DNBR_BINS gives
# 0 = unburnt, 1 = low, 2 = moderate-low, 3 = moderate-high, 4 = high.
# Source: Key, C.H. & Benson, N.C. (2006).
DNBR_BINS = [0.10, 0.27, 0.44, 0.66]
DNBR_CLASS_NAMES = ["unburnt", "low", "moderate-low", "moderate-high", "high"]

# Reliability of the severity of each fire (our own limits, not a standard).
# high: >= 2 usable dates before and after, < 20 % of the burnt area without data;
# medium: a single date in some window, but < 5 % without data; low: the rest, and
# fires with < 30 ha in Spain; none: no usable dates, or > 50 % without data.
RELIABILITY_MIN_DATES = 2  # with two dates a cloud missed by the SCL can be noticed
RELIABILITY_HIGH_MAX_MISSING_PCT = 20
RELIABILITY_MEDIUM_MAX_MISSING_PCT = 5
SEVERITY_MAX_MISSING_PCT = 50  # above it the figures describe less than half the fire
RELIABILITY_MIN_AREA_SPAIN_HA = MIN_FIRE_AREA_HA  # little data below the inventory size
FIRE_SEVERITY_FILE = SEVERITY_DIR / "fire_severity.parquet"  # one row per large fire
STAC_DIR = SEVERITY_DIR / "stac"  # static STAC catalog of our own dNBR rasters
STAC_RESULTS_COLLECTION = "severity-dnbr"

# ---------------------------------------------------------------------------
# Publication (pygeoapi)
# ---------------------------------------------------------------------------
PUBLICATION_FILE = PROCESSED_DIR / "publication" / "wildfires.gpkg"  # one layer per collection
# Community outlines drawn with less detail, only to serve them fast (figures unchanged)
PUBLICATION_SIMPLIFY_M = 200
API_URL = "http://localhost:5000"  # pygeoapi, started with "pixi run serve"

# ---------------------------------------------------------------------------
# Figures
# ---------------------------------------------------------------------------
# Fire perimeter style on imagery: cyan line with a black halo
# (matplotlib.patheffects), readable over both green vegetation and red burns.
PERIMETER_COLOR = "cyan"
PERIMETER_WIDTH = 1.8
PERIMETER_HALO_COLOR = "black"
PERIMETER_HALO_WIDTH = 3.5  # total stroke width of the halo, drawn under the line
