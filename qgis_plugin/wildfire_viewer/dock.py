"""Side panel of the plugin. For now, only its two settings, which QGIS remembers."""

from qgis.core import QgsSettings
from qgis.gui import QgsDockWidget, QgsFileWidget
from qgis.PyQt.QtWidgets import QFormLayout, QGroupBox, QLineEdit, QVBoxLayout, QWidget

API_KEY = "wildfire_viewer/api_url"
FOLDER_KEY = "wildfire_viewer/raster_folder"
DEFAULT_API = "http://localhost:5000"


class WildfireDock(QgsDockWidget):
    """Panel with the address of the API and the folder of the severity rasters."""

    def __init__(self, iface):
        super().__init__("Wildfire viewer", iface.mainWindow())
        self.setObjectName("WildfireViewerDock")  # QGIS uses it to remember the position
        self.iface = iface

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(self.settings_box())
        layout.addStretch()
        self.setWidget(content)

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
