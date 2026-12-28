"""The graphics items of the diagram: blocks with their pins, and wires."""

from __future__ import annotations

from itertools import zip_longest
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsRectItem,
    QStyleOptionGraphicsItem,
    QWidget,
)

from input_automation.engine.pins import Pin
from input_automation.gui import icons
from input_automation.gui.descriptions import (
    BLOCK_DESCRIPTIONS,
    BLOCK_GROUPS,
    block_name,
    block_style,
    format_value,
    pin_title,
)
from input_automation.gui.theme import colors
from input_automation.project.pins import PinDirection, PinDType

if TYPE_CHECKING:
    from input_automation.gui.canvas import BlockCanvas


BLOCK_WIDTH = 190
TITLE_HEIGHT = 42
PIN_ROW = 24
PORT = 10
PORT_MARGIN = 6  # how far next to a port a click still counts
WIRE_HIT_WIDTH = 12
PAD = 7
RADIUS = 12
SHADOW = 4  # room around a block for its shadow and ports

# Settings that are only shown on a block when they differ from the default.
# The Properties panel always shows them.
_RARE_SETTINGS = {"DT", "DEVICE", "UNIT", "TEMPLATE", "REFERENCE"}


def format_pin_value(value: bool | int | float | str | None) -> str:
    """Render a pin's current value for live monitoring (``None`` -> empty)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class BlockItem(QGraphicsRectItem):
    """One block: title bar, body, input pins on the left, output pins on the right."""

    def __init__(
        self,
        block_id: str,
        type_name: str,
        input_pins: tuple[Pin, ...] = (),
        output_pins: tuple[Pin, ...] = (),
        parameters: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(0, 0, BLOCK_WIDTH, TITLE_HEIGHT)
        self.block_id = block_id
        self.type_name = type_name
        self.input_pins = list(input_pins)
        self.output_pins = list(output_pins)
        self.parameters: dict[str, Any] = dict(parameters or {})
        self._canvas: BlockCanvas | None = None
        self._pin_values: dict[
            tuple[PinDirection, str], bool | int | float | str | None
        ] = {}
        self._rows: list[tuple[Pin | None, Pin | None]] = []
        self._wired: set[tuple[PinDirection, str]] = set()
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self.relayout()
        self.setToolTip(self._block_tooltip())

    def source_of(self, input_name: str) -> str | None:
        """``block.pin`` that drives the input pin, or ``None`` if it is not wired."""
        for src_block, src_pin, dst_block, dst_pin in self._canvas.wires() if self._canvas else ():
            if (dst_block, dst_pin) == (self.block_id, input_name):
                return f"{src_block}.{src_pin}"
        return None

    # -- geometry ---------------------------------------------------------

    def relayout(self) -> None:
        """Arrange the pins: first signals, then one row for each setting."""
        if self._canvas is not None:
            self._wired = self._canvas.wired_pins(self.block_id)
        signals = [pin for pin in self.input_pins if self._is_signal(pin)]
        settings = [
            pin for pin in self.input_pins if not self._is_signal(pin) and self._is_shown(pin)
        ]
        self._rows = list(zip_longest(signals, self.output_pins))
        self._rows += [(pin, None) for pin in settings]
        self.prepareGeometryChange()
        self.setRect(0, 0, BLOCK_WIDTH, TITLE_HEIGHT + 2 * PAD + len(self._rows) * PIN_ROW)
        self.update()

    @staticmethod
    def _is_signal(pin: Pin) -> bool:
        """Whether a pin is there to be wired, rather than set once."""
        return pin.value is None or pin.dtype is PinDType.BOOL

    def _is_shown(self, pin: Pin) -> bool:
        if pin.name not in _RARE_SETTINGS or (PinDirection.INPUT, pin.name) in self._wired:
            return True
        return self.parameters.get(pin.name, pin.value) != pin.value

    def boundingRect(self) -> QRectF:
        margin = SHADOW + PORT / 2
        return self.rect().adjusted(-margin, -margin, margin, margin)

    def setPos(self, *args: Any) -> None:
        super().setPos(*args)
        # Qt does not deliver ItemPositionHasChanged on setPos (nor while an
        # item is being dragged), so wires would freeze in place when a
        # block moves. Notify the canvas so all wire geometry is recomputed.
        if self._canvas is not None:
            self._canvas._block_moved(self)

    def input_pin_names(self) -> list[str]:
        return [pin.name for pin in self.input_pins]

    def output_pin_names(self) -> list[str]:
        return [pin.name for pin in self.output_pins]

    def input_pin(self, name: str) -> Pin:
        for pin in self.input_pins:
            if pin.name == name:
                return pin
        raise KeyError(f"block {self.block_id!r}: no input pin {name!r}")

    def output_pin(self, name: str) -> Pin:
        for pin in self.output_pins:
            if pin.name == name:
                return pin
        raise KeyError(f"block {self.block_id!r}: no output pin {name!r}")

    def port_rect(self, pin_name: str, direction: PinDirection) -> QRectF:
        """Port rect in item coordinates, centered on the edge of the block."""
        side = 0 if direction is PinDirection.INPUT else 1
        pins = self.output_pins if side else self.input_pins
        if all(pin.name != pin_name for pin in pins):
            raise KeyError(f"block {self.block_id!r}: no {direction.value} pin {pin_name!r}")
        y = TITLE_HEIGHT / 2  # of pins without a row
        for index, row in enumerate(self._rows):
            pin = row[side]
            if pin is not None and pin.name == pin_name:
                y = self._row_y(index)
        return QRectF(side * BLOCK_WIDTH - PORT / 2, y - PORT / 2, PORT, PORT)

    @staticmethod
    def _row_y(index: int) -> float:
        """Vertical center of a row."""
        return TITLE_HEIGHT + PAD + (index + 0.5) * PIN_ROW

    def _ports(self) -> list[tuple[Pin, PinDirection]]:
        """Pins that can be wired. No block has a text output, so text cannot."""
        return [
            (pin, direction)
            for row in self._rows
            for pin, direction in zip(row, (PinDirection.INPUT, PinDirection.OUTPUT), strict=True)
            if pin is not None and pin.dtype is not PinDType.STRING
        ]

    def port_at(self, position: QPointF) -> tuple[str, PinDirection] | None:
        """The port at or right next to ``position`` (item coordinates)."""
        margin = PORT_MARGIN
        for pin, direction in self._ports():
            area = self.port_rect(pin.name, direction)
            if area.adjusted(-margin, -margin, margin, margin).contains(position):
                return pin.name, direction
        return None

    def port_scene_pos(self, pin_name: str, direction: PinDirection) -> QPointF:
        center = self.port_rect(pin_name, direction).center()
        return self.scenePos() + center

    def set_pin_values(
        self, values: dict[tuple[PinDirection, str], bool | int | float | str | None]
    ) -> None:
        """Store live pin values (from the scan engine) and repaint."""
        if values == self._pin_values:
            return
        self._pin_values = dict(values)
        self.refresh_tooltip()
        self.update()

    def pin_value(
        self, direction: PinDirection, pin_name: str
    ) -> bool | int | float | str | None:
        """Return the last live value for ``direction`` + ``pin_name``."""
        return self._pin_values.get((direction, pin_name))

    # -- painting ---------------------------------------------------------

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget  # unused
        c = colors()
        rect = self.rect()
        style = block_style(self.type_name)

        painter.setPen(Qt.PenStyle.NoPen)
        shade = QColor(0, 0, 0, 40 if c.dark else 14)
        painter.setBrush(shade)
        for spread in range(SHADOW, 0, -2):
            shadow = rect.adjusted(-spread / 2, 0, spread / 2, spread)
            painter.drawRoundedRect(shadow, RADIUS + 1, RADIUS + 1)
        painter.setBrush(c.card)
        painter.setPen(QPen(c.accent, 2) if self.isSelected() else QPen(c.border, 1))
        painter.drawRoundedRect(rect, RADIUS, RADIUS)

        hue = c.hue(BLOCK_GROUPS[style.group])
        paint_icon_tile(painter, QRectF(10, 8, 26, 26), self.type_name, hue)
        name = block_name(self.type_name, self.block_id)
        numbered = name.startswith(style.title)
        bold, small = _font(1.0, bold=True), _font(0.8)
        title = QRectF(44, 8, rect.width() - 54, 26)
        if numbered:
            _text(painter, title, name, bold, c.text)
        else:  # a name of its own, with the kind of block below
            _text(painter, title.adjusted(0, -4, 0, -10), name, bold, c.text)
            _text(painter, title.adjusted(0, 13, 0, 4), style.title, small, c.dim)
        painter.setPen(QPen(c.border, 1))
        painter.drawLine(QPointF(1, TITLE_HEIGHT), QPointF(rect.width() - 1, TITLE_HEIGHT))

        label = _font(0.9)
        for index, (left, right) in enumerate(self._rows):
            row = QRectF(13, self._row_y(index) - PIN_ROW / 2, rect.width() - 26, PIN_ROW)
            if right is not None:
                text = self._pin_label(PinDirection.OUTPUT, right)
                _text(painter, row, text, label, c.text, Qt.AlignmentFlag.AlignRight)
                row.setRight(row.right() - QFontMetricsF(label).horizontalAdvance(text) - 8)
            if left is not None:
                text = pin_title(self.type_name, left.name)
                _text(painter, row, text, label, c.text if self._is_signal(left) else c.dim)
                row.setLeft(row.left() + QFontMetricsF(label).horizontalAdvance(text) + 8)
                value, missing = self._input_text(left)
                color = c.hue("orange") if missing else c.text
                side = Qt.AlignmentFlag.AlignLeft if right else Qt.AlignmentFlag.AlignRight
                _text(painter, row, value, label, color, side)
        for pin, direction in self._ports():
            self._paint_port(painter, pin, direction)

    def _paint_port(self, painter: QPainter, pin: Pin, direction: PinDirection) -> None:
        """A ring; filled if wired, green while the signal is on."""
        c = colors()
        area = self.port_rect(pin.name, direction)
        wired = (direction, pin.name) in self._wired
        color = c.dim if pin.dtype is PinDType.BOOL else c.hue("teal")
        if self._live_value(direction, pin.name) is True:
            color, wired = c.live, True
        if self._canvas is not None and self._canvas.accepts_wire(self.block_id, pin, direction):
            color, wired = c.accent, True
            area.adjust(-2, -2, 2, 2)
        painter.setPen(QPen(c.card, 1))  # hides the border of the block
        painter.setBrush(c.card)
        painter.drawEllipse(area.adjusted(-1, -1, 1, 1))
        painter.setPen(QPen(color, 1.8))
        painter.setBrush(_mixed(color, c.card) if wired else c.card)
        painter.drawEllipse(area.adjusted(1, 1, -1, -1))

    def _live_value(
        self, direction: PinDirection, pin_name: str
    ) -> bool | int | float | str | None:
        """The pin's value, but only while the engine runs."""
        if self._canvas is None or not self._canvas.is_live():
            return None
        return self._pin_values.get((direction, pin_name))

    def _pin_label(self, direction: PinDirection, pin: Pin) -> str:
        """Title of a pin plus, while running, its number. On/off is shown by the port."""
        title = pin_title(self.type_name, pin.name)
        value = self._live_value(direction, pin.name)
        if value is None or isinstance(value, bool):
            return title
        return f"{title}  {format_value(pin.name, value)}"

    def _input_text(self, pin: Pin) -> tuple[str, bool]:
        """Value to show next to an input pin, and whether it still has to be set."""
        value = self._live_value(PinDirection.INPUT, pin.name)
        if value is None and (PinDirection.INPUT, pin.name) not in self._wired:
            value = self.parameters.get(pin.name, pin.value)
        if pin.name == "CODE" and not value:
            return "not set", True
        if pin.name == "REGION" and not value:
            return "whole screen", False
        if value is None or isinstance(value, bool):
            return "", False
        return format_value(pin.name, value), False

    def refresh_tooltip(self) -> None:
        self.setToolTip(self._block_tooltip())

    def _block_tooltip(self) -> str:
        """Tooltip text: block identity, pins with dtypes, and live values.

        Pins are painted inside the block item rather than being separate
        items, so the pin name / dtype / direction and the current live value
        are reported here instead of as per-pin hover tips.
        """
        lines = [f"{self.type_name} · {self.block_id}"]
        if self.type_name in BLOCK_DESCRIPTIONS:
            lines.append(BLOCK_DESCRIPTIONS[self.type_name])
        if self.input_pins:
            parts = [f"{pin.name} ({pin.dtype.value})" for pin in self.input_pins]
            lines.append("inputs: " + ", ".join(parts))
        if self.output_pins:
            parts = [f"{pin.name} ({pin.dtype.value})" for pin in self.output_pins]
            lines.append("outputs: " + ", ".join(parts))
        live = []
        for (direction, name) in sorted(self._pin_values):
            value = self._pin_values[(direction, name)]
            if value is not None:
                live.append(f"{name}={format_pin_value(value)}")
        if live:
            lines.append("values: " + ", ".join(live))
        return "\n".join(lines)

    def itemChange(
        self, change: QGraphicsItem.GraphicsItemChange, value: Any
    ) -> Any:
        if (
            change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged
            and self._canvas is not None
        ):
            self._canvas._block_moved(self)
        return super().itemChange(change, value)


def _font(scale: float, *, bold: bool = False) -> QFont:
    font = QFont()
    font.setPointSizeF(font.pointSizeF() * scale)
    font.setBold(bold)
    return font


def _text(
    painter: QPainter,
    area: QRectF,
    text: str,
    font: QFont,
    color: QColor,
    align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
) -> None:
    """One line of text, shortened to fit."""
    painter.setFont(font)
    painter.setPen(color)
    text = QFontMetricsF(font).elidedText(text, Qt.TextElideMode.ElideRight, area.width() + 1)
    flags = align | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextDontClip
    painter.drawText(area, int(flags), text)


def _mixed(color: QColor, background: QColor) -> QColor:
    """``color`` as it looks on ``background``, without transparency."""
    a = color.alphaF()
    return QColor.fromRgbF(
        color.redF() * a + background.redF() * (1 - a),
        color.greenF() * a + background.greenF() * (1 - a),
        color.blueF() * a + background.blueF() * (1 - a),
    )


def paint_icon_tile(painter: QPainter, area: QRectF, type_name: str, hue: QColor) -> None:
    """The icon of a block type on a softly tinted square."""
    tint = QColor(hue)
    tint.setAlphaF(0.16)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(tint)
    painter.drawRoundedRect(area, 7, 7)
    inset = (area.width() - icons.SIZE) / 2
    icons.render(painter, type_name, area.adjusted(inset, inset, -inset, -inset), hue)


class CurveItem(QGraphicsLineItem):
    """A line drawn as a curve that leaves and arrives horizontally."""

    def _curve(self) -> QPainterPath:
        start, end = self.line().p1(), self.line().p2()
        reach = QPointF(min(max(abs(end.x() - start.x()) / 2, 40), 160), 0)
        path = QPainterPath(start)
        path.cubicTo(start + reach, end - reach, end)
        return path

    def setLine(self, line: QLineF) -> None:  # type: ignore[override]
        if line != self.line():
            self.prepareGeometryChange()
            super().setLine(line)

    def shape(self) -> QPainterPath:
        """A wider area than the thin line, so that wires can be hit."""
        stroker = QPainterPathStroker()
        stroker.setWidth(WIRE_HIT_WIDTH)
        return stroker.createStroke(self._curve())

    def boundingRect(self) -> QRectF:
        half = WIRE_HIT_WIDTH / 2
        return self._curve().boundingRect().adjusted(-half, -half, half, half)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget  # unused
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(self.pen())
        painter.drawPath(self._curve())


class WireItem(CurveItem):
    """One directed wire: src block/pin -> dst block/pin."""

    def __init__(
        self,
        src_block: str,
        src_pin: str,
        dst_block: str,
        dst_pin: str,
    ) -> None:
        super().__init__()
        self.src_block = src_block
        self.src_pin = src_pin
        self.dst_block = dst_block
        self.dst_pin = dst_pin
        self._on = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(-1)  # behind the blocks
        self.setToolTip(f"{src_block}.{src_pin} → {dst_block}.{dst_pin}")
        self.refresh_pen()

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.src_block, self.src_pin, self.dst_block, self.dst_pin)

    def set_on(self, on: bool) -> None:
        """Highlight the wire while its signal is on."""
        if on != self._on:
            self._on = on
            self.refresh_pen()

    def refresh_pen(self) -> None:
        c = colors()
        if self.isSelected():
            self.setPen(QPen(c.accent, 3))
        elif self._on:
            self.setPen(QPen(c.live, 2.5))
        else:
            self.setPen(QPen(_mixed(c.dim, c.canvas), 2))

    def itemChange(
        self, change: QGraphicsItem.GraphicsItemChange, value: Any
    ) -> Any:
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.refresh_pen()
        return super().itemChange(change, value)
