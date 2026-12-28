"""The look of the program: libadwaita's colours and shapes, in Qt.

There is no Adwaita style for Qt 6, so this module builds one from Qt's
Fusion style, a palette and a style sheet. It follows the desktop's light/dark
preference and accent colour. This is the only place that defines colours;
everything that paints itself asks :func:`colors`.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

THEME_SETTING_KEY = "gui/color-scheme"
SYSTEM, LIGHT, DARK = "system", "light", "dark"

_ASSETS = Path(__file__).parent / "assets"

# name: (background, text on light, text on dark) -- libadwaita's accents
_HUES: dict[str, tuple[str, str, str]] = {
    "blue": ("#3584e4", "#0461be", "#81d0ff"),
    "teal": ("#2190a4", "#007184", "#7bdff4"),
    "green": ("#3a944a", "#15772e", "#8de698"),
    "yellow": ("#c88800", "#905300", "#ffc057"),
    "orange": ("#ed5b00", "#b62200", "#ff9c5b"),
    "red": ("#e62d42", "#c00023", "#ff888c"),
    "pink": ("#d56199", "#a2326c", "#ffa0d8"),
    "purple": ("#9141ac", "#8939a4", "#fba7ff"),
    "slate": ("#6f8396", "#526678", "#bbd1e5"),
}


@dataclass(frozen=True)
class Colors:
    """Named colours of one scheme."""

    dark: bool
    window: QColor
    sidebar: QColor
    canvas: QColor
    grid: QColor
    card: QColor
    popover: QColor
    text: QColor
    dim: QColor
    border: QColor
    control: QColor  # background of buttons and entries
    control_hover: QColor
    accent: QColor
    accent_text: QColor  # readable on the window background
    live: QColor  # signals that are on

    def hue(self, name: str) -> QColor:
        """A named hue that is readable on cards and the window."""
        return QColor(_HUES[name][2 if self.dark else 1])


def _alpha(color: QColor, alpha: float) -> QColor:
    result = QColor(color)
    result.setAlphaF(alpha)
    return result


@cache
def _scheme(dark: bool, accent: str) -> Colors:
    text = QColor("#ffffff" if dark else "#333338")
    return Colors(
        dark=dark,
        window=QColor("#222226" if dark else "#fafafb"),
        sidebar=QColor("#2a2a2e" if dark else "#f0f0f2"),
        canvas=QColor("#1a1a1d" if dark else "#f4f4f6"),
        grid=_alpha(text, 0.10 if dark else 0.14),
        card=QColor("#323237" if dark else "#ffffff"),
        popover=QColor("#36363a" if dark else "#ffffff"),
        text=text,
        dim=_alpha(text, 0.62 if dark else 0.68),
        border=_alpha(text, 0.12 if dark else 0.15),
        control=_alpha(text, 0.10 if dark else 0.08),
        control_hover=_alpha(text, 0.15 if dark else 0.13),
        accent=QColor(_HUES[accent][0]),
        accent_text=QColor(_HUES[accent][2 if dark else 1]),
        live=QColor("#57e389" if dark else "#2ec27e"),
    )


_current = [_scheme(False, "blue")]


def colors() -> Colors:
    """The colours in use right now."""
    return _current[0]


@cache
def desktop_setting(schema: str, key: str) -> str:
    """A setting of the GNOME desktop that Qt does not report; empty if unknown."""
    if shutil.which("gsettings") is None:
        return ""
    command = ["gsettings", "get", schema, key]
    try:
        output = subprocess.run(command, capture_output=True, text=True, timeout=2).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    return output.strip().strip("'")


def _desktop_accent() -> str:
    name = desktop_setting("org.gnome.desktop.interface", "accent-color")
    return name if name in _HUES else "blue"


def apply_theme(app: QApplication, settings: QSettings) -> str:
    """Give *app* the look chosen in *settings*, by default that of the desktop.

    Return the active scheme, ``"dark"`` or ``"light"``.
    """
    choice = str(settings.value(THEME_SETTING_KEY, SYSTEM))
    hints = app.styleHints()
    # Also reaches what Qt draws itself, such as the title bars of dialogs.
    wanted = {LIGHT: Qt.ColorScheme.Light, DARK: Qt.ColorScheme.Dark}.get(
        choice, Qt.ColorScheme.Unknown
    )
    hints.setColorScheme(wanted)
    dark = choice == DARK or (choice != LIGHT and hints.colorScheme() is Qt.ColorScheme.Dark)
    scheme = _scheme(dark, _desktop_accent())
    _current[0] = scheme
    if app.style().name().lower() != "fusion":
        app.setStyle("Fusion")
    app.setPalette(_palette(scheme))
    sheet = _style_sheet(scheme)
    if app.styleSheet() != sheet:
        app.setStyleSheet(sheet)
    return DARK if dark else LIGHT


def _palette(c: Colors) -> QPalette:
    role = QPalette.ColorRole
    palette = QPalette(c.window)
    for name, color in {
        role.Window: c.window,
        role.WindowText: c.text,
        role.Base: c.popover,
        role.AlternateBase: c.sidebar,
        role.Text: c.text,
        role.Button: c.card,
        role.ButtonText: c.text,
        role.Highlight: c.accent,
        role.HighlightedText: QColor("#ffffff"),
        role.Accent: c.accent,
        role.Link: c.accent_text,
        role.ToolTipBase: c.popover,
        role.ToolTipText: c.text,
        role.PlaceholderText: c.dim,
    }.items():
        palette.setColor(name, color)
    faded = _alpha(c.text, 0.4)
    for name in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, name, faded)
    return palette


def _css(color: QColor) -> str:
    return f"rgba({color.red()}, {color.green()}, {color.blue()}, {color.alphaF():.3f})"


def _style_sheet(c: Colors) -> str:
    text, dim, border = _css(c.text), _css(c.dim), _css(c.border)
    control, hover, pressed = _css(c.control), _css(c.control_hover), _css(_alpha(c.text, 0.22))
    accent, accent_hover = _css(c.accent), _css(c.accent.lighter(112))
    error = _css(c.hue("red"))
    faded = _css(_alpha(c.text, 0.4))

    def image(name: str) -> str:
        return f'url("{(_ASSETS / f"{name}-{DARK if c.dark else LIGHT}.svg").as_posix()}")'

    return f"""
QDialog, QMessageBox {{ background: {_css(c.window)}; }}
QToolTip {{
    background: {_css(c.popover)}; color: {text};
    border: 1px solid {border}; padding: 6px 8px;
}}

/* Buttons */
QPushButton, QToolButton {{
    background: {control}; color: {text}; border: none;
    border-radius: 9px; padding: 6px 14px; min-height: 22px; font-weight: 600;
}}
QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {pressed}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {faded}; }}
QPushButton:focus, QToolButton:focus {{ outline: none; }}
QPushButton:default {{ background: {accent}; color: white; }}
QPushButton:default:hover {{ background: {accent_hover}; }}
QPushButton[kind="destructive"] {{ color: {error}; }}
QPushButton[kind="icon"] {{ padding: 6px 7px; }}
QToolButton[kind="flat"] {{ background: transparent; padding: 6px 7px; }}
QToolButton[kind="flat"]:hover {{ background: {control}; }}
QToolButton[kind="flat"]:pressed, QToolButton[kind="flat"]:checked {{ background: {hover}; }}
QToolButton::menu-indicator {{ image: none; }}
QToolButton[kind="split"] {{ padding-right: 28px; }}
QToolButton::menu-button {{
    border: none; border-left: 1px solid {border}; width: 22px;
    border-top-right-radius: 9px; border-bottom-right-radius: 9px;
}}
QToolButton::menu-button:hover {{ background: {hover}; }}
QToolButton::menu-arrow {{ image: {image("chevron")}; width: 14px; height: 14px; }}
QToolButton[kind="run"] {{ background: {accent}; color: white; padding: 6px 16px 6px 12px; }}
QToolButton[kind="run"]:hover {{ background: {accent_hover}; }}
QToolButton[kind="run"]:checked {{ background: {_css(QColor(_HUES["red"][0]))}; }}
QToolButton[kind="window"] {{
    background: {control}; border-radius: 12px; padding: 0;
    min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px;
}}
QToolButton[kind="window"]:hover {{ background: {hover}; }}

/* Entries */
QLineEdit, QComboBox, QAbstractSpinBox {{
    background: {control}; color: {text};
    border: 2px solid transparent; border-radius: 9px; padding: 4px 8px; min-height: 22px;
    selection-background-color: {accent}; selection-color: white;
}}
QLineEdit:hover, QComboBox:hover, QAbstractSpinBox:hover {{ background: {hover}; }}
QLineEdit:focus, QComboBox:focus, QComboBox:on, QAbstractSpinBox:focus {{
    border-color: {_css(_alpha(c.accent, 0.7))};
}}
QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{ color: {faded}; }}
QLineEdit QToolButton, QLineEdit QToolButton:hover {{
    background: transparent; padding: 0; min-height: 0;
}}
QComboBox QLineEdit, QAbstractSpinBox QLineEdit {{
    background: transparent; border: none; padding: 0; min-height: 0;
}}
QLineEdit#blockName {{ background: transparent; padding: 2px 4px; font-weight: 700; }}
QLineEdit#blockName:hover {{ background: {control}; }}
QComboBox::drop-down {{ border: none; width: 26px; }}
QComboBox::down-arrow {{ image: {image("chevron")}; width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{
    background: {_css(c.popover)}; color: {text}; border: 1px solid {border};
    padding: 4px; outline: none;
    selection-background-color: {hover}; selection-color: {text};
}}
QComboBox QAbstractItemView::item {{ min-height: 30px; padding: 0 6px; border-radius: 6px; }}
QAbstractSpinBox {{ padding-right: 64px; }}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    subcontrol-origin: border; width: 30px; border: none; border-left: 1px solid {border};
}}
QAbstractSpinBox::up-button {{
    subcontrol-position: center right; height: 34px;
    border-top-right-radius: 9px; border-bottom-right-radius: 9px;
}}
QAbstractSpinBox::down-button {{ subcontrol-position: center right; right: 31px; height: 34px; }}
QAbstractSpinBox::up-button:hover, QAbstractSpinBox::down-button:hover {{ background: {hover}; }}
QAbstractSpinBox::up-arrow {{ image: {image("plus")}; width: 14px; height: 14px; }}
QAbstractSpinBox::down-arrow {{ image: {image("minus")}; width: 14px; height: 14px; }}

/* Menus */
QMenu {{
    background: {_css(c.popover)}; color: {text};
    border: 1px solid {border}; border-radius: 12px; padding: 6px;
}}
QMenu::item {{ padding: 7px 28px 7px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {hover}; }}
QMenu::item:disabled {{ color: {faded}; background: transparent; }}
QMenu::separator {{ height: 1px; background: {border}; margin: 6px 0; }}
QMenu::indicator {{ width: 14px; height: 14px; margin-left: 6px; }}

/* Scroll bars: a thin overlay-like handle without arrows */
QScrollBar {{ background: transparent; border: none; margin: 0; }}
QScrollBar:vertical {{ width: 10px; }}
QScrollBar:horizontal {{ height: 10px; }}
QScrollBar::handle {{ background: {_css(_alpha(c.text, 0.25))}; border-radius: 3px; margin: 2px; }}
QScrollBar::handle:hover {{ background: {_css(_alpha(c.text, 0.45))}; }}
QScrollBar::handle:vertical {{ min-height: 32px; }}
QScrollBar::handle:horizontal {{ min-width: 32px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* Window parts */
QMainWindow {{ background: transparent; }}
QMainWindow::separator {{ background: {border}; width: 1px; height: 1px; }}
QWidget#sidebar {{ background: {_css(c.sidebar)}; }}
QWidget#sidebar QScrollArea, QWidget#sidebarContent {{ background: transparent; border: none; }}
QStatusBar {{
    background: transparent; color: {dim}; border-top: 1px solid {border};
    font-size: 9pt; padding-left: 8px;
}}
QStatusBar::item {{ border: none; }}
QGraphicsView {{ border: none; border-top: 1px solid {border}; background: {_css(c.canvas)}; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QLabel[kind="heading"] {{ font-weight: 700; }}
QLabel[kind="dim"] {{ color: {dim}; }}
QLabel[kind="caption"] {{ color: {dim}; font-size: 9pt; }}
QFrame#zoom {{
    background: {_css(c.popover)}; border: 1px solid {border}; border-radius: 12px;
}}
QLabel#toast {{
    background: #45454a; color: white; border-radius: 18px;
    padding: 9px 20px; font-weight: 600;
}}
"""
