"""Entry point of the plugin: QGIS calls classFactory when it loads it."""


def classFactory(iface):
    """Return the plugin object; `iface` gives access to the QGIS window."""
    from .plugin import WildfireViewer

    return WildfireViewer(iface)
