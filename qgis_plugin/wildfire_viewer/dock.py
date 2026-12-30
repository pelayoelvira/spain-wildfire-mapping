"""Side panel of the plugin.

Choose a community and a year, load its fires, read their figures and see their severity raster.
"""

import math
import os

from qgis.core import (
    NULL,
    Qgis,
    QgsCategorizedSymbolRenderer,
    QgsColorRampShader,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsProject,
    QgsProperty,
    QgsRasterLayer,
    QgsRasterShader,
    QgsRectangle,
    QgsRendererCategory,
    QgsSettings,
    QgsSingleBandPseudoColorRenderer,
    QgsSymbolLayer,
    QgsVectorLayer,
)
from qgis.gui import QgsDockWidget, QgsFileWidget
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .severity import CLASSES, NO_SEVERITY, NO_SEVERITY_COLOR, class_expression, color_expression

API_KEY = "wildfire_viewer/api_url"
FOLDER_KEY = "wildfire_viewer/raster_folder"
DEFAULT_API = "http://localhost:5000"

# Written here because they do not change: the panel opens even if the server is off
COMMUNITIES = [
    "Andalucía", "Aragón", "Canarias", "Cantabria", "Castilla y León", "Castilla-La Mancha",
    "Cataluña/Catalunya", "Ciudad Autónoma de Ceuta", "Ciudad Autónoma de Melilla",
    "Comunidad de Madrid", "Comunidad Foral de Navarra", "Comunitat Valenciana", "Extremadura",
    "Galicia", "Illes Balears", "La Rioja", "País Vasco/Euskadi", "Principado de Asturias",
    "Región de Murcia",
]
YEARS = range(2017, 2026)


def number(value, decimals: int = 0) -> str:
    """Number with thousands separator, or a dash if there is no data."""
    return "-" if value == NULL else f"{value:,.{decimals}f}"


class WildfireDock(QgsDockWidget):
    """Panel with the selector, the figures and the settings."""

    def __init__(self, iface):
        super().__init__("Wildfire viewer", iface.mainWindow())
        self.setObjectName("WildfireViewerDock")  # QGIS uses it to remember the position
        self.iface = iface
        self.layer_id = ""  # the fires layer on the map
        self.raster_id = ""  # the severity raster on the map

        self.community = QComboBox()
        self.community.addItems(COMMUNITIES)
        self.year = QComboBox()
        self.year.addItems([str(year) for year in YEARS])
        button = QPushButton("Load fires")
        button.clicked.connect(self.load_fires)
        self.summary = QLabel("Choose a community and a year.")
        self.fire = QLabel()
        self.raster_button = QPushButton("Show severity raster")
        self.raster_button.setEnabled(False)  # only for a selected fire with severity
        self.raster_button.clicked.connect(self.show_raster)
        for label in (self.summary, self.fire):
            label.setWordWrap(True)

        content = QWidget()
        layout = QVBoxLayout(content)
        for widget in (self.community, self.year, button, self.summary, self.fire,
                       self.raster_button):
            layout.addWidget(widget)
        layout.addStretch()
        layout.addWidget(self.settings_box())
        scroll = QScrollArea()  # nothing is cut when the panel is small
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        self.setWidget(scroll)

    # Loading

    def api_layer(self, collection: str, name: str) -> QgsVectorLayer:
        """Collection of the API filtered by community and year.

        QGIS sends the filter to the server and goes through all the pages of the answer.
        """
        layer = QgsVectorLayer(f"url='{self.api_url()}' typename='{collection}'", name, "OAPIF")
        if layer.isValid():
            layer.setSubsetString(f"\"ccaa_name\"='{self.community.currentText()}' "
                                  f"AND \"year\"={self.year.currentText()}")
        return layer

    def load_fires(self):
        """Replace the fires on the map with those of the chosen community and year."""
        place = f"{self.community.currentText()} {self.year.currentText()}"
        self.summary.setText(f"Loading {place}...")
        self.summary.repaint()  # QGIS waits a few seconds for the answer
        layer = self.api_layer("fires", f"Fires {place}")
        if not layer.isValid():
            self.summary.setText(f"The API does not answer at {self.api_url()}. "
                                 "Start it with: pixi run serve")
            return
        fires = list(layer.getFeatures())  # reads every page
        totals = next(self.api_layer("ccaa_year", "totals").getFeatures(), None)
        if totals is None or len(fires) != totals["n_fires"]:
            self.summary.setText(f"{place}: the download is not complete, try again.")
            return

        QgsProject.instance().removeMapLayer(self.layer_id)  # nothing happens if it is not there
        self.layer_id = ""
        self.remove_raster()
        self.raster_button.setEnabled(False)
        self.fire.setText("")
        self.show_totals(place, totals)
        if not fires:
            return
        self.color_by_severity(layer)
        self.mark_selected(layer, filled=True)
        layer.selectionChanged.connect(self.show_fire)
        QgsProject.instance().addMapLayer(layer)
        self.layer_id = layer.id()
        self.zoom_to(layer, fires)
        self.iface.setActiveLayer(layer)
        self.iface.actionSelect().trigger()  # ready to click on a fire
        self.fire.setText("Click on a fire to see its figures.")

    def color_by_severity(self, layer: QgsVectorLayer):
        """Colour each perimeter by the class of its mean dNBR; grey if it has no severity."""
        colors = [(name, color) for name, _, color, _ in CLASSES]
        categories = []
        for name, color in colors + [(NO_SEVERITY, NO_SEVERITY_COLOR)]:
            # the outline is measured on the screen: a tiny fire is still seen as a dot
            small = name == NO_SEVERITY
            symbol = QgsFillSymbol.createSimple({"color": color,
                                                 "outline_color": color if small else "#404040",
                                                 "outline_width": "0.7" if small else "0.2"})
            categories.append(QgsRendererCategory(name, symbol, name))
        renderer = QgsCategorizedSymbolRenderer(class_expression(), categories)
        renderer.setOrderBy(QgsFeatureRequest.OrderBy(
            [QgsFeatureRequest.OrderByClause("is_large", True)]))  # large fires on top
        renderer.setOrderByEnabled(True)
        layer.setRenderer(renderer)

    def mark_selected(self, layer: QgsVectorLayer, filled: bool):
        """Thicker outline for the selected fire, with the colour of its class or without fill.

        By default QGIS paints it yellow, which looks like one more class.
        """
        symbol = QgsFillSymbol.createSimple({"outline_color": "#404040", "outline_width": "1",
                                             "style": "solid" if filled else "no"})
        symbol.symbolLayer(0).setDataDefinedProperty(
            QgsSymbolLayer.Property.FillColor, QgsProperty.fromExpression(color_expression()))
        symbol.symbolLayer(0).setDataDefinedProperty(  # a dark outline is not seen on dark grey
            QgsSymbolLayer.Property.StrokeColor,
            QgsProperty.fromExpression("if(\"severity_dnbr_mean\" IS NULL, 'cyan', '#404040')"))
        selection = layer.selectionProperties()
        selection.setSelectionSymbol(symbol)
        selection.setSelectionRenderingMode(Qgis.SelectionRenderingMode.CustomSymbol)
        layer.triggerRepaint()

    def zoom_to(self, layer: QgsVectorLayer, fires: list):
        """Show all the fires, in the CRS of the map."""
        extent = QgsRectangle()
        for fire in fires:
            extent.combineExtentWith(fire.geometry().boundingBox())
        canvas = self.iface.mapCanvas()
        to_map = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(),
                                        QgsProject.instance())
        extent = to_map.transformBoundingBox(extent)
        extent.scale(1.1)
        canvas.setExtent(extent)
        canvas.refresh()

    # Severity raster

    def show_raster(self):
        """Open the dNBR raster of the selected fire, under its perimeter, and zoom to it."""
        layer = QgsProject.instance().mapLayer(self.layer_id)
        if layer is None:  # the user took the fires off the map
            return
        fire = layer.selectedFeatures()[0]
        path = f"{self.raster_folder()}/{fire['fire_id']}_dnbr.tif"
        if not self.raster_folder() or not os.path.exists(path):
            self.iface.messageBar().pushWarning(
                "Wildfire viewer", f"{fire['fire_id']}_dnbr.tif is not in the folder of the "
                                   "severity rasters. Choose the folder in Settings.")
            return
        self.remove_raster()
        raster = QgsRasterLayer(path, f"Severity {fire['fire_id']}")
        self.color_raster(raster)
        QgsProject.instance().addMapLayer(raster, False)  # False: we choose its position
        fires_node = QgsProject.instance().layerTreeRoot().findLayer(self.layer_id)
        group = fires_node.parent()
        group.insertLayer(group.children().index(fires_node) + 1, raster)
        self.raster_id = raster.id()
        self.mark_selected(layer, filled=False)  # the fill would hide the raster
        self.zoom_to(layer, [fire])

    def color_raster(self, raster: QgsRasterLayer):
        """Colour each pixel by its class: same thresholds and colours as the perimeters."""
        upper_bounds = [lower for _, lower, _, _ in CLASSES[1:]] + [math.inf]
        ramp = QgsColorRampShader()
        ramp.setColorRampType(QgsColorRampShader.Type.Discrete)
        ramp.setColorRampItemList([
            QgsColorRampShader.ColorRampItem(upper, QColor(color), name)
            for upper, (name, _, color, _) in zip(upper_bounds, CLASSES)])
        shader = QgsRasterShader()
        shader.setRasterShaderFunction(ramp)
        raster.setRenderer(QgsSingleBandPseudoColorRenderer(raster.dataProvider(), 1, shader))

    def remove_raster(self):
        """Take the raster off the map, if there is one."""
        QgsProject.instance().removeMapLayer(self.raster_id)
        self.raster_id = ""

    # Figures

    def show_totals(self, place: str, row):
        """Figures of the community in that year."""
        self.summary.setText(
            f"<b>{place}</b><br>"
            f"Fires: {number(row['n_fires'])} ({number(row['n_large'])} over 500 ha)<br>"
            f"Burnt area: {number(row['burnt_ha'])} ha<br>"
            f"Hotspots: {number(row['n_hotspots'])}<br>"
            f"Exposed buildings: {number(row['n_buildings_exposed'])}<br>"
            f"Exposed dwellings: {number(row['n_dwellings_exposed'])}<br>"
            "<i>Hectares, hotspots and buildings are those inside the community, also from fires "
            "that burnt mostly in a neighbouring one.</i>")

    def show_fire(self):
        """Figures of the fire selected on the map."""
        layer = QgsProject.instance().mapLayer(self.layer_id)
        selected = layer.selectedFeatures()
        self.remove_raster()  # it was the one of the previous fire
        self.mark_selected(layer, filled=True)
        self.raster_button.setEnabled(
            len(selected) == 1 and selected[0]["severity_dnbr_mean"] != NULL)
        if len(selected) != 1:
            self.fire.setText("Select one fire to see its figures.")
            return
        row = selected[0]
        duration = (f", detected during {number(row['detection_duration_h'])} h"
                    if row["n_hotspots"] else "")
        dates = " to ".join(row[field].toString("yyyy-MM-dd") for field in ("start_date", "end_date"))
        self.fire.setText(
            f"<b>{row['main_municipality'] or 'Shared land'}</b> ({row['fire_id']})<br>"
            f"{dates}<br>"
            f"Area: {number(row['area_total_ha'])} ha ({number(row['area_spain_ha'])} in Spain)<br>"
            f"Hotspots: {number(row['n_hotspots'])}{duration}<br>"
            f"Exposed buildings: {number(row['n_buildings_exposed'])}<br>"
            f"Exposed dwellings: {number(row['n_dwellings_exposed'])}<br>"
            + self.severity_text(row))

    def severity_text(self, row) -> str:
        """Mean dNBR, share of each class and reliability, or why there is no severity."""
        if not row["is_large"]:
            return "Severity: not computed (500 ha or less)"
        if row["severity_dnbr_mean"] == NULL:
            return f"No severity: {row['severity_reliability_reason']}"
        shares = "".join(f"<br><span style='background-color:{color}'>&nbsp;&nbsp;&nbsp;</span> {name}: "
                         f"{number(row[field], 1)} %" for name, _, color, field in CLASSES)
        return (f"Mean dNBR: {number(row['severity_dnbr_mean'], 3)}{shares}<br>"
                f"Reliability: {row['severity_reliability']} "
                f"({row['severity_reliability_reason']})")

    # Settings

    def settings_box(self) -> QGroupBox:
        """The two settings, saved as soon as they change."""
        settings = QgsSettings()
        self.api = QLineEdit(settings.value(API_KEY, DEFAULT_API))
        self.api.textChanged.connect(lambda: QgsSettings().setValue(API_KEY, self.api_url()))

        self.folder = QgsFileWidget()
        self.folder.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.folder.setFilePath(settings.value(FOLDER_KEY, ""))
        self.folder.fileChanged.connect(
            lambda: QgsSettings().setValue(FOLDER_KEY, self.raster_folder()))

        box = QGroupBox("Settings")
        form = QFormLayout(box)
        form.addRow("API address", self.api)
        form.addRow("Severity rasters", self.folder)
        return box

    def api_url(self) -> str:
        """Address of the API without spaces or a final slash."""
        return self.api.text().strip().rstrip("/")

    def raster_folder(self) -> str:
        """Folder of the rasters with forward slashes, which QGIS opens also in WSL paths."""
        return self.folder.filePath().strip().replace("\\", "/")
