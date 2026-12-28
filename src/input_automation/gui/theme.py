"""Light/dark theme and the palette-derived colors of custom-drawn items."""

from __future__ import annotations

from PySide6.QtCore import (
    QSettings,
)
from PySide6.QtGui import (
    QColor,
    QPalette,
)
from PySide6.QtWidgets import (
    QApplication,
)

# -- theming (issue #17: dark mode + Adwaita design) ------------------------
# The GUI runs on GNOME Wayland, so the Adwaita style is the native look.
# Dark mode is an explicit, persisted QPalette override so it works regardless
# of the GTK theme variant in force.
THEME_SETTING_KEY = "gui/theme"
_THEME_STYLE = "adwaita"
_THEME_FALLBACK_STYLE = "Fusion"

# Dark palette tuned to Adwaita's dark look (surface/base/text/highlight).
DARK_PALETTE: dict[QPalette.ColorRole, QColor] = {
    QPalette.ColorRole.Window: QColor(46, 46, 46),
    QPalette.ColorRole.WindowText: QColor(238, 238, 238),
    QPalette.ColorRole.Base: QColor(35, 35, 35),
    QPalette.ColorRole.AlternateBase: QColor(46, 46, 46),
    QPalette.ColorRole.Text: QColor(238, 238, 238),
    QPalette.ColorRole.Button: QColor(56, 56, 56),
    QPalette.ColorRole.ButtonText: QColor(238, 238, 238),
    QPalette.ColorRole.Highlight: QColor(52, 101, 164),
    QPalette.ColorRole.HighlightedText: QColor(255, 255, 255),
    QPalette.ColorRole.ToolTipBase: QColor(46, 46, 46),
    QPalette.ColorRole.ToolTipText: QColor(238, 238, 238),
    QPalette.ColorRole.PlaceholderText: QColor(160, 160, 160),
}


def apply_theme(app: QApplication, settings: QSettings) -> str:
    """Apply the Adwaita style and the light/dark palette from *settings*.

    Returns the active theme name (``"dark"`` or ``"light"``). The Adwaita
    style is requested first and silently falls back to Fusion when the
    Adwaita style plugin is unavailable (e.g. headless/offscreen test runs).
    """
    if not app.setStyle(_THEME_STYLE):  # pragma: no cover - style plugin env
        app.setStyle(_THEME_FALLBACK_STYLE)
    theme = str(settings.value(THEME_SETTING_KEY, "light"))
    if theme == "dark":
        palette = app.palette()
        for role, color in DARK_PALETTE.items():
            palette.setColor(role, color)
        app.setPalette(palette)
    else:
        app.setPalette(app.style().standardPalette())
    return theme


# -- theme-aware colors for custom-drawn canvas elements (issue #20) -------
# BlockItem and WireItem paint themselves (QGraphicsItem.paint / QPen), so
# they do not automatically follow the Adwaita theme. Derive their colors
# from the application palette so blocks, wires and pins adapt to the
# light/dark theme instead of using hardcoded hex colors.


def app_palette() -> QPalette:
    app = QApplication.instance()
    if isinstance(app, QApplication):
        return app.palette()
    return QPalette()


def title_background(palette: QPalette, selected: bool) -> QColor:
    base = palette.color(QPalette.ColorRole.Button)
    return base.darker(115) if selected else base


def body_background(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.Base)


def border_color(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.Mid)


def pin_label_color(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.Text)


def input_pin_color(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.Highlight)


def output_pin_color(palette: QPalette) -> QColor:
    return palette.color(QPalette.ColorRole.Mid)
