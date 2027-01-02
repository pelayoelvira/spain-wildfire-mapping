"""Figures for the report, the presentation and the README.

Reads the final tables and rasters and draws them; no result is computed again here.

Run: pixi run python -m docs.figures   (images in docs/figures/)
"""

import logging
from pathlib import Path

import geopandas as gpd
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import rioxarray
import shapely
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

from qgis_plugin.wildfire_viewer.severity import CLASSES  # same classes and colours
from src import config

log = logging.getLogger(__name__)

OUT_DIR = Path(__file__).parent / "figures"
EXAMPLE_FIRE = "ES-2023-214617"  # Valdés, the fire of the pilot study
CANARY_CRS = "EPSG:4083"
CANARY_CODE = "05"
OUTLINE_TOLERANCE_M = 500  # outlines simplified only to draw them

INK, MUTED, LAND, BORDER = "#222222", "#666666", "#eeeeec", "#a8a8a4"
BURNT, SMALL_FIRE = "#a63603", "#e6a06a"
RESIDENTIAL, OTHER_USE, UNKNOWN_USE = "#2a6fbb", "#b9c0c8", "#ffffff"
PCT_BINS = [0, 1, 2.5, 5, 10, 100]  # % of the community burnt at least once
PCT_COLORS = ["#feedde", "#fdbe85", "#fd8d3c", "#d94801", "#7f2704"]
DATE_COLORS = ["#f2b3d9", "#dd66b0", "#7a2a8f", "#1b0030"]  # one hue, light to dark

INSIDE, NEAR, STRIP = "#d7191c", "#f08c00", "#fde3bf"
NOT_EXPOSED = "#7d7d7d"
# Notch of the example fire shown in detail, with many buildings near its edge, EPSG:25829
DETAIL_BOX = (705400, 4821950, 707850, 4824400)

SPANISH_CLASSES = ["sin quemar", "baja", "moderada-baja", "moderada-alta", "alta"]
SHORT_NAMES = {"Principado de Asturias": "Asturias", "Cataluña/Catalunya": "Cataluña",
               "Comunidad de Madrid": "Madrid", "Región de Murcia": "Murcia",
               "Comunidad Foral de Navarra": "Navarra", "País Vasco/Euskadi": "País Vasco",
               "Ciudad Autónoma de Ceuta": "Ceuta", "Ciudad Autónoma de Melilla": "Melilla"}


def es(value: float, decimals: int = 0) -> str:
    """Number written the Spanish way: 1.185.621 or 8,5."""
    return f"{value:,.{decimals}f}".translate(str.maketrans(",.", ".,"))


def load_communities() -> gpd.GeoDataFrame:
    """Community totals, with outlines simplified together so that no gaps appear."""
    ccaa = gpd.read_parquet(config.AGGREGATES_DIR / "ccaa.parquet").to_crs(config.CRS_METRIC)
    ccaa["geometry"] = shapely.coverage_simplify(ccaa.geometry.values, OUTLINE_TOLERANCE_M)
    ccaa["name"] = ccaa["ccaa_name"].replace(SHORT_NAMES)
    return ccaa


def finish(fig: plt.Figure, title: str, name: str) -> Path:
    """Add the title and save the image (sources and notes go in the caption of the report)."""
    fig.suptitle(title, x=0.02, ha="left", fontsize=11, fontweight="bold", color=INK)
    path = OUT_DIR / name
    fig.savefig(path, dpi=200, facecolor="white")
    plt.close(fig)
    log.info("Saved %s", path)
    return path


def spain_axes() -> tuple[plt.Figure, plt.Axes, plt.Axes]:
    """Map of Spain with the Canary Islands in a box (own UTM zone and scale)."""
    fig, main = plt.subplots(figsize=(7, 6), layout="constrained")
    canary = main.inset_axes([0.69, 0.0, 0.31, 0.19])
    main.set_axis_off()
    canary.set(xticks=[], yticks=[])
    canary.spines[:].set_color(BORDER)
    canary.set_title("Canarias (otra escala)", fontsize=6.5, color=MUTED, pad=2)
    return fig, main, canary


def plot_both(layer: gpd.GeoDataFrame, main: plt.Axes, canary: plt.Axes, **style) -> None:
    """Draw a layer on the mainland map and on the Canary box, each in its projection."""
    islands = layer["ccaa_code"] == CANARY_CODE
    for part, crs, ax in ((layer[~islands], config.CRS_METRIC, main),
                          (layer[islands], CANARY_CRS, canary)):
        if len(part):
            part.to_crs(crs).plot(ax=ax, **style)
            ax.set(xlabel="", ylabel="")  # GeoPandas writes the axis names of the CRS


def fires_map(fires: gpd.GeoDataFrame, ccaa: gpd.GeoDataFrame) -> Path:
    """Figure 1: every fire of the inventory, the large ones highlighted."""
    fig, main, canary = spain_axes()
    plot_both(ccaa, main, canary, color=LAND, edgecolor=BORDER, linewidth=0.4)
    large = fires["is_large"]
    # An outline of the same colour keeps the small fires visible at this scale
    plot_both(fires[~large], main, canary, color=SMALL_FIRE, edgecolor=SMALL_FIRE, linewidth=0.9)
    plot_both(fires[large], main, canary, color=BURNT, edgecolor=BURNT, linewidth=0.5)
    main.legend(handles=[
        Patch(color=BURNT, label=f"Más de 500 ha ({es(large.sum())} incendios)"),
        Patch(color=SMALL_FIRE, label=f"De 30 a 500 ha ({es((~large).sum())})")],
        loc="lower left", fontsize=7.5, frameon=False)
    return finish(fig, f"Incendios forestales de más de 30 ha en España, 2017–2025 "
                  f"({es(len(fires))})",
                  "01_incendios_espana.png")


def hectares_by_year(fires: gpd.GeoDataFrame) -> Path:
    """Figure 2: hectares burnt in Spain each year."""
    hectares = fires.groupby(fires["year"].astype(int))["area_spain_ha"].sum()
    fig, ax = plt.subplots(figsize=(7, 3.8), layout="constrained")
    bars = ax.bar(hectares.index, hectares / 1000, width=0.65, color=BURNT)
    ax.set_xticks(hectares.index)
    ax.bar_label(bars, [es(v / 1000) for v in hectares], padding=2, fontsize=8, color=INK)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.set_yticks([])  # every bar has its value
    ax.tick_params(length=0, labelsize=8, colors=INK)
    return finish(fig, "Superficie quemada en España por año, 2017–2025 (miles de hectáreas)",
                  "02_hectareas_por_anio.png")


def burnt_share_map(ccaa: gpd.GeoDataFrame) -> Path:
    """Figure 3: share of each community burnt at least once (reburnt land counts once)."""
    fig, main, canary = spain_axes()
    column = "pct_area_ever_burnt"
    plot_both(ccaa, main, canary, column=column, cmap=ListedColormap(PCT_COLORS),
              norm=BoundaryNorm(PCT_BINS, len(PCT_COLORS)), edgecolor="white", linewidth=0.6)
    for _, row in ccaa[~ccaa["name"].isin(["Ceuta", "Melilla"])].iterrows():
        islands = row["ccaa_code"] == CANARY_CODE
        outline = gpd.GeoSeries([row.geometry], crs=ccaa.crs).to_crs(
            CANARY_CRS if islands else ccaa.crs)
        point = outline.representative_point().iloc[0]
        (canary if islands else main).annotate(
            es(row[column], 1), (point.x, point.y), ha="center", va="center", fontsize=7.5,
            color=INK, path_effects=[pe.Stroke(linewidth=2, foreground="white"), pe.Normal()])
    labels = ["Menos de 1 %", "1–2,5 %", "2,5–5 %", "5–10 %", "Más de 10 %"]
    main.legend(handles=[Patch(color=c, label=t) for c, t in zip(PCT_COLORS, labels)],
                loc="lower left", fontsize=7.5, frameon=False)
    return finish(fig, "Superficie de cada comunidad quemada al menos una vez, 2017–2025 (%)",
                  "03_porcentaje_quemado_ccaa.png")


def exposure_by_community(ccaa: gpd.GeoDataFrame) -> Path:
    """Figure 4: buildings exposed in each community, by residential status."""
    table = ccaa.sort_values("n_buildings_exposed")
    fig, ax = plt.subplots(figsize=(7, 5.2), layout="constrained")
    left = np.zeros(len(table))
    for column, color, label in (
            ("n_residential_exposed", RESIDENTIAL, "Residenciales"),
            ("n_residential_no", OTHER_USE, "No residenciales"),
            ("n_residential_unknown", UNKNOWN_USE, "Uso desconocido (solo País Vasco)")):
        unknown = color == UNKNOWN_USE
        # Zeros as empty values: a bar without width would still draw its edge
        ax.barh(table["name"], table[column].where(table[column] > 0), left=left,
                height=0.7, color=color, edgecolor=INK if unknown else "white",
                hatch="////" if unknown else None,
                linewidth=0.4, label=f"{label}: {es(table[column].sum())}")
        left += table[column].to_numpy()
    for y, total in enumerate(table["n_buildings_exposed"]):
        ax.text(total + 200, y, es(total), va="center", fontsize=7.5, color=INK)
    ax.spines[:].set_visible(False)
    ax.set_xticks([])
    ax.tick_params(length=0, labelsize=8, colors=INK)
    ax.legend(loc="lower right", fontsize=8, frameon=False)
    return finish(fig, "Edificios expuestos a incendios por comunidad, 2017–2025 "
                  f"({es(table['n_buildings_exposed'].sum())})",
                  "04_edificios_expuestos_ccaa.png")


def perimeter_style(scale: float = 1) -> dict:
    """Cyan line with a black halo; `scale` makes it thinner."""
    halo = pe.Stroke(linewidth=config.PERIMETER_HALO_WIDTH * scale,
                     foreground=config.PERIMETER_HALO_COLOR)
    return {"color": config.PERIMETER_COLOR, "linewidth": config.PERIMETER_WIDTH * scale,
            "path_effects": [halo, pe.Normal()]}


def fire_axes(perimeter: gpd.GeoDataFrame, scale: float = 1) -> tuple[plt.Figure, plt.Axes]:
    """Map of one fire in its UTM zone, with its perimeter and a scale bar."""
    fig, ax = plt.subplots(figsize=(7, 6.6), layout="constrained")
    perimeter.boundary.plot(ax=ax, zorder=2, **perimeter_style(scale))
    xmin, ymin, xmax, ymax = perimeter.total_bounds
    ax.set(xlim=(xmin - 800, xmax + 800), ylim=(ymin - 1500, ymax + 800))
    ax.plot([xmin, xmin + 5000], [ymin - 900] * 2, color=INK, linewidth=2)
    ax.text(xmin + 2500, ymin - 750, "5 km", ha="center", va="bottom", fontsize=8, color=INK)
    ax.set_axis_off()
    return fig, ax


def perimeter_key() -> Line2D:
    """Legend entry of the perimeter."""
    return Line2D([], [], label="Perímetro de EFFIS", **perimeter_style())


def hotspots_map(fire: gpd.GeoDataFrame) -> Path:
    """Figure 5: EFFIS perimeter and FIRMS hotspots of one fire, by detection date (UTC)."""
    hotspots = gpd.read_parquet(config.HOTSPOTS_DIR, filters=[("fire_id", "==", EXAMPLE_FIRE)])
    hotspots = hotspots.to_crs(fire.crs)
    fig, ax = fire_axes(fire)
    fire.plot(ax=ax, color=LAND, zorder=1)
    days = hotspots["detected_at"].dt.date
    months = {3: "marzo", 4: "abril"}
    handles = [perimeter_key()]
    for day, color in zip(sorted(days.unique()), DATE_COLORS, strict=True):
        points = hotspots[days == day]
        points.plot(ax=ax, color=color, markersize=14, edgecolor="white", linewidth=0.3, zorder=3)
        handles.append(Line2D([], [], marker="o", linestyle="", color=color, markersize=5,
                              label=f"Focos del {day.day} de {months[day.month]}: "
                                    f"{es(len(points))}"))
    ax.legend(handles=handles, title="Fecha de detección en UTC", title_fontsize=8,
              loc="lower right", fontsize=8, frameon=False)
    return finish(fig, "Integración de fuentes: perímetro de EFFIS y focos de FIRMS, Valdés 2023",
                  "05_valdes_effis_firms.png")


def severity_map(fire: gpd.GeoDataFrame) -> Path:
    """Figure 6: severity inside the perimeter, with the classes and colours of the plugin."""
    row = fire.iloc[0]
    raster = rioxarray.open_rasterio(config.SEVERITY_DIR / f"{EXAMPLE_FIRE}_dnbr.tif", masked=True)
    dnbr = raster.squeeze().rio.clip(fire.geometry)
    classes = np.where(dnbr.isnull(), np.nan, np.digitize(dnbr, config.DNBR_BINS))
    shares = [100 * np.mean(classes[~np.isnan(classes)] == i) for i in range(len(CLASSES))]
    log.info("Share of each class in the map: %s", np.round(shares, 2))

    fig, ax = fire_axes(fire)
    xmin, ymin, xmax, ymax = dnbr.rio.bounds()
    colors = [color for _, _, color, _ in CLASSES]
    ax.imshow(classes, extent=(xmin, xmax, ymin, ymax), cmap=ListedColormap(colors),
              vmin=-0.5, vmax=len(colors) - 0.5, interpolation="nearest", zorder=1)
    limits = ["< 0,10", "0,10–0,27", "0,27–0,44", "0,44–0,66", "> 0,66"]
    handles = [perimeter_key()] + [
        Patch(facecolor=color, edgecolor=BORDER, linewidth=0.4,
              label=f"{name} ({limit}): {es(row[field], 1)} %")
        for (_, _, color, field), name, limit in zip(CLASSES, SPANISH_CLASSES, limits)]
    ax.legend(handles=handles, title="Severidad (dNBR, Key y Benson)", title_fontsize=8,
              loc="lower right", fontsize=8, frameon=False)
    return finish(fig, "Severidad del incendio de Valdés 2023 con Sentinel-2",
                  "06_valdes_severidad.png")


def exposure_map(fire: gpd.GeoDataFrame) -> Path:
    """Figure 7: buildings exposed to one fire, with an unburnt notch in detail."""
    exposed = gpd.read_parquet(config.EXPOSURE_DIR / "buildings_exposed",
                               filters=[("fire_id", "==", EXAMPLE_FIRE)]).to_crs(fire.crs)
    # Same strip as in src/exposure: the holes of the perimeter are not filled
    strip = fire.buffer(config.EXPOSURE_BUFFER_M, quad_segs=config.EXPOSURE_BUFFER_QUAD_SEGS)
    colors = exposed["exposure"].map({"inside": INSIDE, "within_100m": NEAR})

    fig, ax = fire_axes(fire, scale=0.45)
    strip.plot(ax=ax, color=STRIP, zorder=0)
    fire.plot(ax=ax, color=LAND, zorder=1)
    points = exposed.representative_point()
    points.plot(ax=ax, color=colors, markersize=7, edgecolor="white", linewidth=0.2, zorder=3)

    # Detail: real outlines of the buildings, also of those that are not exposed
    box = gpd.GeoSeries([shapely.box(*DETAIL_BOX)], crs=fire.crs)
    nearby = gpd.read_parquet(config.BUILDINGS_DIR / f"province={fire['province_code'].iloc[0]}",
                              bbox=tuple(box.to_crs(config.CRS_STORAGE).total_bounds))
    others = nearby[~nearby["building_id"].isin(exposed["building_id"])].to_crs(fire.crs)
    detail = ax.inset_axes([0.6, 0.02, 0.4, 0.41])
    strip.plot(ax=detail, color=STRIP, zorder=0)
    fire.plot(ax=detail, color=LAND, zorder=1)
    fire.boundary.plot(ax=detail, zorder=2, **perimeter_style(0.7))
    others.plot(ax=detail, color=NOT_EXPOSED, edgecolor=NOT_EXPOSED, linewidth=2.5, zorder=3)
    exposed.plot(ax=detail, color=colors, edgecolor=colors, linewidth=2.5, zorder=3)
    xmin, ymin, xmax, ymax = DETAIL_BOX
    detail.set(xlim=(xmin, xmax), ylim=(ymin, ymax), xticks=[], yticks=[],
               xlabel="", ylabel="")
    ax.indicate_inset_zoom(detail, edgecolor=INK, linewidth=0.7, alpha=0.6)

    n_inside = (exposed["exposure"] == "inside").sum()
    dot = {"marker": "o", "linestyle": "", "markersize": 5}
    ax.legend(handles=[
        perimeter_key(),
        Patch(color=STRIP, label="Franja de 100 m"),
        Line2D([], [], color=INSIDE, label=f"Dentro del perímetro: {es(n_inside)}", **dot),
        Line2D([], [], color=NEAR, label=f"A menos de 100 m: {es(len(exposed) - n_inside)}",
               **dot),
        Line2D([], [], color=NOT_EXPOSED, label="No expuesto (solo en el detalle)", **dot)],
        loc="upper left", fontsize=8, frameon=False)
    return finish(fig, f"Edificios expuestos al incendio de Valdés 2023 ({es(len(exposed))})",
                  "07_valdes_edificios_expuestos.png")


def main() -> None:
    """Draw the seven figures."""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    fires = gpd.read_parquet(config.FINAL_FIRES_DIR)
    ccaa = load_communities()
    example = fires[fires["fire_id"] == EXAMPLE_FIRE]
    example = example.to_crs(int(example["utm_epsg"].iloc[0]))

    fires_map(fires, ccaa)
    hectares_by_year(fires)
    burnt_share_map(ccaa)
    exposure_by_community(ccaa)
    hotspots_map(example)
    severity_map(example)
    exposure_map(example)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    main()
