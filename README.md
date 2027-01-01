# Wildfire data integration in Spain (2017–2025)

> Master's project for the subject *Obtención y transformación de información geoespacial* (UPM, 2026-27).
> **Status:** work in progress. The method was first tested in a pilot study of Asturias
> (notebooks 01–03 and the current ingest modules) and is now being extended to all of Spain.

## Goal

1. Integrate wildfire data from different sources (burnt area perimeters, satellite active fires
   and burn severity) into a common data model, for fires larger than 30 ha.
2. Estimate burn severity (dNBR) of the large wildfires (> 500 ha) with Sentinel-2.
3. Quantify the buildings exposed to fire (inside or within 100 m of the burnt perimeter),
   distinguishing residential buildings and dwellings where the source provides them.
4. Aggregate the results by autonomous community, province and municipality.

## Data sources

| Data | Source |
|---|---|
| Burnt area perimeters | EFFIS (Copernicus) |
| Active fires | NASA FIRMS, VIIRS 375 m (REST API) |
| Imagery | Sentinel-2 L2A via STAC (Earth Search, AWS) |
| Administrative boundaries | IGN/CNIG (GML, manual download) |
| Buildings | Cadastres, INSPIRE Buildings (Atom feeds): State Cadastre, and the provincial cadastres of Navarre, Álava, Bizkaia and Gipuzkoa |
| Buildings, contrast only (Navarre and the Basque Country) | Overture Maps (cloud GeoParquet, queried with DuckDB) |

Terms of use and how to cite them: [Data licences and citation](#data-licences-and-citation).

## Before the first run

Two things have to be set up by hand, only once. Everything else is downloaded by the code.

### 1. NASA FIRMS key

Request a free MAP_KEY at <https://firms.modaps.eosdis.nasa.gov/api/map_key/> and save it in a file
named `.env` at the project root, with one line: `FIRMS_MAP_KEY=your_key`. The file is ignored by
Git; never put the key in the code.

### 2. Administrative boundaries (manual download)

The administrative boundaries are the only data that have to be downloaded by hand, because the
CNIG server rejects automatic downloads. The IGN OGC API serves the same boundaries, but the
municipalities alone take about 700 MB and the connection is often dropped.

1. Open this link in a browser (67 MB):
   <https://centrodedescargas.cnig.es/CentroDescargas/documentos/atom/au/lineas_limite_gml.zip>
2. Save the file as `data/raw/ign/lineas_limite_gml.zip`, without extracting it.
3. Check it: `pixi run python -m src.ingest.ign`

Version used here: downloaded on 2026-12-16, files dated 2026-12-09, SHA-256
`aefe8b246f733b716f26a5424917db6ad546f17899d71895bb022c6b74a0ff5e`. A newer version also works; the
check only shows a warning.

## Run the pipeline

```bash
pixi run pipeline                # every stage, in order
pixi run pipeline --from fires   # from one stage to the end
```

It first checks the two manual steps above and then runs 13 stages: `requirements`, `boundaries`,
`effis`, `firms`, `cadastres`, `overture`, `fires`, `hotspots`, `buildings`, `exposure`, `severity`,
`results` and `publication`. It stops at the first stage that fails. Downloads and severity rasters
already on disk are reused, so a run that was cut can be started again; with everything on disk it
takes about 20 minutes. From zero, the downloads take about 2 hours (2.5 GB) and the severity of the
290 large fires several more, better overnight.

**Overture release.** Overture only keeps its last two releases online. This project uses
2026-12-16.0 (`OVERTURE_RELEASE` in `src/config.py`); when it is gone, the pipeline takes the latest
one and shows a warning. The Overture figures may then change a little, but they are only a contrast
in Navarre and the Basque Country: the building figures of the project come from the cadastres.

### With Apache Airflow

The same stages can be run from Airflow, which shows the state, duration and log of each one. The
project does not need it: the command above does the same work.

```bash
pixi run airflow                 # start Airflow; stop it with Ctrl+C
```

Open <http://localhost:8080>, choose the DAG `wildfires_spain` and press *Trigger*. There is one task
per stage, and each one waits only for the stages whose files it reads (`DEPENDENCIES` in
`pipeline/wildfire_dag.py`). If one fails, only the ones that need it are not run. They run one at a
time, to save memory. The stages that download data (`effis`, `firms`, `cadastres`, `overture`,
`severity`) are tried once more after 5 minutes.

This setup (`airflow standalone`, without password) is **only for local development**, not for
production. The web only listens on this computer (`127.0.0.1`).

![Complete run of the DAG in Airflow](docs/screenshots/airflow_dag.png)

## OGC API (pygeoapi)

The results are served as OGC API – Features collections: `fires` (one per fire), `ccaa` (totals
2017–2025 by autonomous community) and `ccaa_year` (by community and year). They are read from a
GeoPackage built from the final tables.

```bash
pixi run python -m src.storage.publication   # build the GeoPackage (only once, or after new results)
pixi run serve                               # start the server; stop it with Ctrl+C
```

Then open <http://localhost:5000>. If the server runs in WSL, `localhost` also works from Windows
a few seconds after starting. Some requests:

| Request | Answer |
|---|---|
| `/collections/fires/items?year=2023` | Fires of 2023 |
| `/collections/fires/items?year=2023&ccaa_name=Principado de Asturias` | Fires of 2023 in Asturias |
| `/collections/fires/items?bbox=-6.8,43.2,-6.3,43.6` | Fires that touch a box |
| `/collections/fires/items/ES-2023-214617` | One fire by its id |
| `/collections/ccaa_year/items/03-2023` | Asturias in 2023 |

Add `f=json` to get GeoJSON instead of a web page. Filter by `year`: the standard `datetime`
parameter has no effect with this data source. With the server running,
`pixi run test` compares the answers with the final tables (pytest).

In QGIS: *Layer > Add Layer > Add WFS / OGC API – Features Layer*, new connection with the URL
`http://localhost:5000` and version *OGC API – Features*.

![Fires of 2023 in Asturias served by pygeoapi](docs/screenshots/pygeoapi_fires_asturias_2023.png)

## QGIS plugin

*Wildfire viewer* shows the fires of one autonomous community and year, coloured by the class of
their mean dNBR (grey: no severity), with the figures of the community and of the selected fire.
It needs QGIS 3.34 or later and the server running (`pixi run serve`).

1. Pack it: `pixi run plugin` writes `data/processed/publication/wildfire_viewer.zip`.
2. In QGIS: *Plugins > Manage and Install Plugins > Install from ZIP*.
3. Press the *Wildfire viewer* button, choose a community and a year, and press *Load fires*.
4. Click on a fire to see its figures.
5. For a fire over 500 ha, *Show severity raster* opens its dNBR raster, coloured pixel by pixel
   with the same classes. Choose first the folder `data/processed/severity` in the settings of the
   panel. The raster also covers the surroundings of the fire; the percentages only count the
   burnt area in Spain.

The address of the API is also in the settings.

![Fires of 2023 in Asturias in the QGIS plugin](docs/screenshots/qgis_plugin_asturias_2023.png)

![Severity raster of the Valdés 2023 fire in the QGIS plugin](docs/screenshots/qgis_plugin_severity_valdes.png)

*Background maps: © OpenStreetMap contributors.*

## Technologies

- **Acquisition:** Atom feeds, REST APIs, STAC
- **Processing:** GeoPandas, Xarray, Dask
- **Storage:** GeoParquet + DuckDB, STAC catalog for the raster results
- **ETL orchestration:** Apache Airflow
- **Publication:** OGC API – Features (pygeoapi) and a QGIS plugin in Python

## Repository structure

```
├── notebooks/     # exploration and figures
├── src/           # modules (ingest, transform, storage, exposure, raster)
├── pipeline/      # stages of the project, the command that runs them and the Airflow DAG
├── pygeoapi/      # OGC API configuration
├── qgis_plugin/   # QGIS plugin
├── tests/         # tests of the OGC API (pytest)
└── docs/          # figures and documentation
```

## Data licences and citation

Each source keeps its own terms. The data are not included in this repository; the code downloads
them from the official services. Terms checked on 2026-12-28.

| Source | Terms | Citation |
|---|---|---|
| EFFIS burnt areas | [CC BY 4.0](https://forest-fire.emergency.copernicus.eu/about-effis/data-license), indicating the changes | EFFIS/Wildfire Database, © European Union, 1995–2026. Downloaded on 2026-12-08 |
| NASA FIRMS, VIIRS 375 m | Open data; acknowledgement requested | We acknowledge the use of data from NASA's [FIRMS](https://earthdata.nasa.gov/firms), part of NASA's LANCE and ESDIS. Algorithm: Schroeder et al. (2014), [doi:10.1016/j.rse.2013.12.008](https://doi.org/10.1016/j.rse.2013.12.008) |
| Copernicus Sentinel-2 | [Free, full and open access](https://sentinels.copernicus.eu/documents/247904/690755/Sentinel_Data_Legal_Notice); notice required | Contains modified Copernicus Sentinel data 2017–2025. Accessed through Earth Search (Element 84) on AWS |
| State Cadastre (buildings) | [Own licence](https://www.catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf): derived products are allowed, **redistributing the original data is not** | Dirección General del Catastro |
| Cadastre of Navarre | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Gobierno de Navarra |
| Cadastre of Álava | No conditions apply | Diputación Foral de Álava |
| Cadastre of Bizkaia | Free access, citing the owner | © Bizkaiko Foru Aldundia |
| Cadastre of Gipuzkoa | CC BY-SA (dataset), citing the owner | © Gipuzkoa Provincial Council |
| IGN/CNIG boundaries | [CC BY 4.0](https://www.ign.es/web/ign/portal/politica-datos) | Obra derivada de Base de Datos de Límites Jurisdiccionales de España 2026 CC-BY 4.0 [ign.es](https://www.ign.es) |
| Overture Maps, buildings | [ODbL](https://docs.overturemaps.org/attribution/) | © OpenStreetMap contributors, Overture Maps Foundation, [overturemaps.org](https://overturemaps.org). Release 2026-12-16.0, accessed on 2026-12-19. In the study area it also includes Microsoft (ODbL) and IGN (CC BY 4.0) buildings |

The results of this project are derived products: they are not official statistics nor cadastral
cartography.

## Author

Pelayo Elvira Sánchez
