"""The five severity classes, defined once for the perimeters, the panel and the rasters.

Key and Benson thresholds, the same as src/config.py: the plugin is installed without the rest
of the project, so they are repeated here and tests/test_plugin.py checks that they agree.
"""

# name, lower bound of the mean dNBR, colour (light to dark), field with its share of the fire
CLASSES = [
    ("unburnt", None, "#ffffb2", "severity_pct_unburnt"),
    ("low", 0.10, "#fecc5c", "severity_pct_low"),
    ("moderate-low", 0.27, "#fd8d3c", "severity_pct_moderate_low"),
    ("moderate-high", 0.44, "#f03b20", "severity_pct_moderate_high"),
    ("high", 0.66, "#bd0026", "severity_pct_high"),
]
NO_SEVERITY = "no severity"
NO_SEVERITY_COLOR = "#4d4d4d"  # dark: most of these fires are small and must be seen on a map


def class_expression(field: str = "severity_dnbr_mean") -> str:
    """QGIS expression that gives the name of the class of each fire."""
    cases = [f"WHEN \"{field}\" IS NULL THEN '{NO_SEVERITY}'"]
    for name, lower, _, _ in reversed(CLASSES[1:]):  # from the highest class down
        cases.append(f"WHEN \"{field}\" >= {lower} THEN '{name}'")
    return f"CASE {' '.join(cases)} ELSE '{CLASSES[0][0]}' END"


def color_expression() -> str:
    """QGIS expression that gives the colour of the class of each fire."""
    colors = [(name, color) for name, _, color, _ in CLASSES] + [(NO_SEVERITY, NO_SEVERITY_COLOR)]
    pairs = ", ".join(f"'{name}', '{color}'" for name, color in colors)
    return f"map_get(map({pairs}), {class_expression()})"
