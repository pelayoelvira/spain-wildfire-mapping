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
| Administrative boundaries | IGN (OGC API Features) |
| Buildings | Spanish Cadastre, INSPIRE Buildings (Atom feed) |
| Buildings in the Basque Country and Navarre | Overture Maps (cloud GeoParquet) |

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
