"""Small geographic helpers shared by several phases."""

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from src import config


def utm_epsg(gdf: gpd.GeoDataFrame) -> pd.Series:
    """Measuring CRS (EPSG code) of each geometry: the UTM zone of its longitude.

    A point inside the geometry decides the zone, so a fire is measured in one
    zone even if it crosses a zone limit (the distortion near a limit is small).
    """
    lon = gdf.to_crs(config.CRS_STORAGE).representative_point().x
    epsg = np.full(len(gdf), config.UTM_EAST)
    for west_of, code in reversed(config.UTM_ZONES):  # from east to west, last wins
        epsg = np.where(lon < west_of, code, epsg)
    return pd.Series(epsg, index=gdf.index, name="utm_epsg")


def buffer_m(gdf: gpd.GeoDataFrame, distance: float, epsg: pd.Series) -> gpd.GeoSeries:
    """Buffer in metres, each geometry in its own CRS, returned in the CRS of `gdf`."""
    parts = [g.to_crs(int(code)).buffer(distance).to_crs(gdf.crs)
             for code, g in gdf.groupby(epsg)]
    return pd.concat(parts).reindex(gdf.index)


def area_ha(gdf: gpd.GeoDataFrame, epsg: pd.Series) -> pd.Series:
    """Area in hectares, each geometry in its own CRS."""
    parts = [g.to_crs(int(code)).area / 1e4 for code, g in gdf.groupby(epsg)]
    return pd.concat(parts).reindex(gdf.index)


def valid_polygons(geoms: gpd.GeoSeries) -> gpd.GeoSeries:
    """Repair invalid (multi)polygons and keep only their polygonal parts.

    `make_valid` can return a collection with stray lines or points where a
    polygon touched itself; they have no area, so only the polygons are kept.
    Valid geometries are returned unchanged.
    """
    geoms = geoms.copy()
    bad = ~geoms.is_valid
    fixed = geoms[bad].make_valid()
    polygons = [
        shapely.MultiPolygon([p for p in shapely.get_parts(shapely.get_parts(g))
                              if p.geom_type == "Polygon"])
        if g.geom_type == "GeometryCollection" else g
        for g in fixed
    ]
    geoms[bad] = polygons
    return geoms
