# Wildfire data integration in Spain (2017–2025)

This project combines burnt area perimeters (EFFIS), satellite active fires (NASA FIRMS), Sentinel-2
images and cadastral buildings into one table of the wildfires larger than 30 ha in Spain. For each
fire it gives the burnt area, the satellite detections, the buildings exposed and, above 500 ha, the
burn severity. It started as a pilot study of Asturias and was then extended to the whole country.

![Wildfires larger than 30 ha in Spain, 2017–2025](docs/figures/01_incendios_espana.png)

*Dark: fires larger than 500 ha. Light: 30 to 500 ha. Box: Canary Islands, at another scale.
Sources: EFFIS/Wildfire Database © European Union; boundaries: obra derivada de Base de Datos de
Límites Jurisdiccionales de España 2026 CC-BY 4.0 ign.es.*

## Key results

- **2,705 fires** burnt **1,185,621 ha** in Spain; 2022 and 2025 add up to 59 % of that area.
- The **290 fires larger than 500 ha** are 11 % of the fires and 79 % of the burnt area.
- **130,810 satellite detections** were matched to 2,228 of the fires.
- **77,678 buildings** were inside a burnt perimeter or less than 100 m from it.
- **Severity maps** (dNBR, 20 m) for 280 of the 290 large fires.

## How to reproduce it

Requirements: Linux or WSL, [pixi](https://pixi.prefix.dev) and about 7 GB of disk (4 GB of data and 2.5 GB
of software).

### Before the first run

1. Clone the repository and install the environment:

   ```bash
   git clone https://github.com/pelayoelvira/spain-wildfire-mapping.git
   cd spain-wildfire-mapping
   pixi install
   mkdir -p data/raw/ign
   ```

2. Request a free [NASA FIRMS key](https://firms.modaps.eosdis.nasa.gov/api/map_key/) and save it in
   a file named `.env`, in the project folder, with one line: `FIRMS_MAP_KEY=your_key`
3. Download the [IGN/CNIG boundaries](https://centrodedescargas.cnig.es/CentroDescargas/documentos/atom/au/lineas_limite_gml.zip)
   (67 MB) with the browser, because the server rejects automatic downloads, and save the file as
   `data/raw/ign/lineas_limite_gml.zip`, without extracting it.

### Run

```bash
pixi run pipeline                  # everything: downloads, processing and final tables
pixi run python -m docs.figures    # figures
```

The downloads take about 2 hours and the severity several more, better overnight. If the run is cut,
start it again: what is already on disk is reused. With everything downloaded it takes about
20 minutes.

## What it generates

- `data/processed/fires/`: the final table, one row per fire (GeoParquet).
- `data/processed/aggregates/`: totals by community, province and municipality (GeoParquet and CSV).
- `data/processed/severity/`: one raster per large fire (COG) and their STAC catalog.

## Explore the results

- **OGC API (pygeoapi):** run `pixi run serve` and open <http://localhost:5000>.
- **QGIS plugin:** run `pixi run plugin` and, in QGIS, use *Plugins > Install from ZIP* with
  `data/processed/publication/wildfire_viewer.zip`. It needs the OGC API running.
- **Apache Airflow** (optional, runs the same pipeline): run `pixi run airflow`, open
  <http://localhost:8080> and trigger `wildfires_spain`. Only for local use: it has no password.

## Data sources and licences

The data are not in this repository; the code downloads them from the official services.

- **Perimeters:** EFFIS/Wildfire Database, © European Union, 1995–2026
  ([CC BY 4.0](https://forest-fire.emergency.copernicus.eu/about-effis/data-license)).
- **Active fires:** we acknowledge the use of data from NASA's
  [FIRMS](https://earthdata.nasa.gov/firms), part of NASA's LANCE and ESDIS (open data).
- **Images:** contains modified Copernicus Sentinel data 2017–2025
  ([free and open](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice)),
  through Earth Search on AWS.
- **Buildings:** Dirección General del Catastro
  ([own licence](https://www.catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf): the
  original data cannot be redistributed), Gobierno de Navarra (CC BY 4.0), Diputación Foral de Álava
  (no conditions), © Bizkaiko Foru Aldundia (citing the owner) and Gipuzkoa Provincial Council
  (CC BY-SA).
- **Buildings, only as a contrast in Navarre and the Basque Country:** © OpenStreetMap contributors,
  [Overture Maps Foundation](https://docs.overturemaps.org/attribution/) (ODbL), release 2026-12-16.0.
  Overture removes its old releases; with a newer one this contrast may change a little.
- **Boundaries:** obra derivada de Base de Datos de Límites Jurisdiccionales de España 2026
  [CC-BY 4.0 ign.es](https://www.ign.es/web/ign/portal/politica-datos).

## Limitations

- *Exposed* does not mean damaged: it only measures the distance to the burnt area.
- EFFIS perimeters are approximate and only complete above 30 ha; these are not official statistics.
- Every stage has been run, but not the whole pipeline in one go from an empty folder.

## Author

Pelayo Elvira Sánchez. Master's project for *Obtención y transformación de información geoespacial*
(UPM, 2026-27).
