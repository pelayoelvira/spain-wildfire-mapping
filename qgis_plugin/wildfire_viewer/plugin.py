"""Button and side panel of the plugin in the QGIS window."""

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QAction

from .dock import WildfireDock

NAME = "Wildfire viewer"


class WildfireViewer:
    """Adds the button and the panel, and removes them when the plugin is turned off."""

    def __init__(self, iface):
        self.iface = iface

    def initGui(self):
        """Called by QGIS when the plugin is turned on."""
        self.dock = WildfireDock(self.iface)
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.dock)

        self.action = QAction(NAME, self.iface.mainWindow())
        self.dock.setToggleVisibilityAction(self.action)  # the button shows or hides the panel
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToMenu(NAME, self.action)

    def unload(self):
        """Called by QGIS when the plugin is turned off: leave the window as it was."""
        self.iface.removeToolBarIcon(self.action)
        self.iface.removePluginMenu(NAME, self.action)
        self.iface.removeDockWidget(self.dock)
        self.dock.deleteLater()
