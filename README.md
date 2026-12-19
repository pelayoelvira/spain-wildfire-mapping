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

Source: *Base de Datos de Límites Jurisdiccionales de España*, CC BY 4.0
[ign.es](https://www.ign.es).

## Technologies

- **Acquisition:** Atom feeds, REST APIs, STAC
- **Processing:** GeoPandas, Xarray, Dask
- **Storage:** GeoParquet + DuckDB, STAC catalog for the raster results
- **ETL orchestration:** Apache Airflow
- **Publication:** OGC API – Features (pygeoapi) and a QGIS plugin in Python

## Repository structure

```
├── notebooks/     # exploration and figures
├── src/           # pipeline modules (ingest, transform, storage, exposure, raster)
├── dags/          # Apache Airflow DAG
├── pygeoapi/      # OGC API configuration
├── qgis_plugin/   # QGIS plugin
└── docs/          # figures and documentation
```

## Author

Pelayo Elvira Sánchez
