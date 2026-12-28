"""Symbolic icons, drawn in the colour they are asked for.

They are part of the program because the system's icon theme may lack them,
and because Qt does not recolour the system's symbolic icons for dark mode.
"""

from __future__ import annotations

from functools import cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

SIZE = 16
_SCALE = 4  # rendered larger than needed, for sharp icons on HiDPI screens


def _dot(x: float, y: float, radius: float = 1.0) -> str:
    return f'<circle cx="{x}" cy="{y}" r="{radius}" fill="currentColor" stroke="none"/>'


def _path(data: str, *, filled: bool = False) -> str:
    return f'<path d="{data}" {"fill=" + chr(34) + "currentColor" + chr(34) if filled else ""}/>'


# Content of a 16 x 16 SVG; lines are stroked in the current colour.
_ICONS: dict[str, str] = {
    # -- window -----------------------------------------------------------
    "new": _path("M9 2H4.5A1.5 1.5 0 0 0 3 3.5v9A1.5 1.5 0 0 0 4.5 14H8M9 2l4 4M9 2v4h4v2")
    + _path("M12 10v5M9.5 12.5h5"),
    "undo": _path("M5.5 3L2.5 6l3 3M2.5 6H10a3.5 3.5 0 0 1 0 7H6"),
    "redo": _path("M10.5 3l3 3-3 3M13.5 6H6a3.5 3.5 0 0 0 0 7h4"),
    "menu": _path("M3 4h10M3 8h10M3 12h10"),
    "run": _path("M5 3.2v9.6L12.8 8z", filled=True),
    "stop": _path("M4.5 4.5h7v7h-7z", filled=True),
    "close": _path("M4.5 4.5l7 7M11.5 4.5l-7 7"),
    "maximize": _path("M4 4h8v8H4z"),
    "minimize": _path("M4 11h8"),
    "sidebar-left": _path("M3.5 2.5h9a1.5 1.5 0 0 1 1.5 1.5v8a1.5 1.5 0 0 1-1.5 1.5h-9"
                          "A1.5 1.5 0 0 1 2 12V4a1.5 1.5 0 0 1 1.5-1.5zM6.5 2.5v11"),
    "sidebar-right": _path("M3.5 2.5h9a1.5 1.5 0 0 1 1.5 1.5v8a1.5 1.5 0 0 1-1.5 1.5"
                           "h-9A1.5 1.5 0 0 1 2 12V4a1.5 1.5 0 0 1 1.5-1.5zM9.5 2.5v11"),
    "search": '<circle cx="7" cy="7" r="4.2"/>' + _path("M10.2 10.2L14 14"),
    "refresh": _path("M13 8a5 5 0 1 1-1.5-3.5M13 2v3h-3"),
    "plus": _path("M8 3.5v9M3.5 8h9"),
    "minus": _path("M3.5 8h9"),
    "fit": _path("M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10"),
    "blocks": _path("M2.5 3h5v4h-5zM8.5 9h5v4h-5zM7.5 5H11v4"),
    # -- blocks -----------------------------------------------------------
    "INPUT": _path("M3 4h10a1.5 1.5 0 0 1 1.5 1.5v5A1.5 1.5 0 0 1 13 12H3a1.5 1.5 0 0 1"
                   "-1.5-1.5v-5A1.5 1.5 0 0 1 3 4zM5.5 9.8h5")
    + _dot(4.5, 7) + _dot(8, 7) + _dot(11.5, 7),
    "OUTPUT": _path("M2 8h7.5M6.8 5L9.8 8l-3 3M8 2.5h4A1.5 1.5 0 0 1 13.5 4v8a1.5 1.5"
                    " 0 0 1-1.5 1.5H8"),
    "CAPTURE": _path("M2.5 5.5V4A1.5 1.5 0 0 1 4 2.5h1.5M10.5 2.5H12A1.5 1.5 0 0 1"
                     " 13.5 4v1.5M13.5 10.5V12a1.5 1.5 0 0 1-1.5 1.5h-1.5M5.5 13.5H4"
                     "A1.5 1.5 0 0 1 2.5 12v-1.5") + _path("M6 6h4v4H6z"),
    "PIXEL_COLOR": _path("M8 2.2C10.5 5 12 7.3 12 9.5a4 4 0 0 1-8 0C4 7.3 5.5 5 8 2.2z"),
    "REGION_COMPARE": _path("M2.5 2.5h7v7h-7z") + _path("M6.5 11.5v2h7v-7h-2"),
    "AND": _path("M4 3h3.5a5 5 0 0 1 0 10H4zM1.5 6H4M1.5 10H4M12.5 8h2"),
    "OR": _path("M3 3c4.5 0 7.5 1.2 9.5 5-2 3.8-5 5-9.5 5 1.8-3.3 1.8-6.7 0-10z"
                "M12.5 8h2M1.5 6h2.6M1.5 10h2.6"),
    "XOR": _path("M5 3c4 0 6.2 1.2 8 5-1.8 3.8-4 5-8 5 1.8-3.3 1.8-6.7 0-10z"
                 "M2.3 3c1.8 3.3 1.8 6.7 0 10M13 8h1.5"),
    "NOT": _path("M3 3l7.5 5L3 13z") + '<circle cx="12.3" cy="8" r="1.6"/>',
    "SR": _path("M4 7.5h8v6H4zM5.5 7.5V5a2.5 2.5 0 0 1 5 0v2.5"),
    "TOGGLE": _path("M5 4.5h6a3.5 3.5 0 0 1 0 7H5a3.5 3.5 0 0 1 0-7z") + _dot(11, 8, 1.8),
    "EQ": _path("M3.5 6h9M3.5 10h9"),
    "NE": _path("M3.5 6h9M3.5 10h9M10.5 3l-5 10"),
    "LT": _path("M11.5 3.5L4 8l7.5 4.5"),
    "GT": _path("M4.5 3.5L12 8l-7.5 4.5"),
    "THRESHOLD": _path("M4.5 2.5L12 6l-7.5 3.5M4.5 13H12"),
    "PASS": _path("M2.5 8h11M10 4.5L13.5 8 10 11.5"),
    "MUX": _path("M2 4h3l4 4h5M2 12h3l1.8-1.8"),
    "TON": _path("M1.5 12.5h7v-9h6") + _path("M3 6h3.5M5.2 4.5L6.7 6 5.2 7.5"),
    "TOF": _path("M1.5 3.5h7v9h6") + _path("M10 6h3.5M12.2 4.5L13.7 6l-1.5 1.5"),
    "TP": _path("M1.5 12.5h3.5v-9h6v9h3.5"),
    "CLK": _path("M1.5 12.5v-9H5v9h3.5v-9H12v9h2.5"),
    "CTU": _path("M4 3v10M7 3v10M10 3v10M2 11.5L12.5 4.5"),
}


def render(painter: QPainter, name: str, area: QRectF, color: QColor) -> None:
    """Paint icon ``name`` into ``area``; unknown names paint a dot."""
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    source = _pixmap(name, color.rgba())
    painter.drawPixmap(area, source, QRectF(source.rect()))


def icon(name: str, color: QColor) -> QIcon:
    """Icon ``name`` for buttons; half transparent while disabled."""
    result = QIcon(_pixmap(name, color.rgba()))
    faded = QColor(color)
    faded.setAlphaF(color.alphaF() * 0.4)
    result.addPixmap(_pixmap(name, faded.rgba()), QIcon.Mode.Disabled)
    return result


@cache
def _pixmap(name: str, rgba: int) -> QPixmap:
    color = QColor.fromRgba(rgba)
    content = _ICONS.get(name, _dot(8, 8, 3)).replace("currentColor", color.name())
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {SIZE} {SIZE}">'
        f'<g fill="none" stroke="{color.name()}" stroke-width="1.5" '
        f'stroke-linecap="round" stroke-linejoin="round">{content}</g></svg>'
    )
    pixmap = QPixmap(SIZE * _SCALE, SIZE * _SCALE)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setOpacity(color.alphaF())
    QSvgRenderer(QByteArray(svg.encode())).render(painter)
    painter.end()
    return pixmap
