"""The graphics items of the diagram: blocks with their pins, and wires."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QPointF,
    QRectF,
    Qt,
)
from PySide6.QtGui import (
    QFont,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsRectItem,
    QStyle,
    QStyleOptionGraphicsItem,
    QWidget,
)

from input_automation.engine.pins import Pin
from input_automation.gui.theme import (
    app_palette,
    body_background,
    border_color,
    input_pin_color,
    output_pin_color,
    pin_label_color,
    title_background,
)
from input_automation.project.pins import PinDirection

if TYPE_CHECKING:
    from input_automation.gui.canvas import BlockCanvas


BLOCK_WIDTH = 160
TITLE_HEIGHT = 26
PIN_ROW = 22
PORT = 10
PORT_MARGIN = 6  # how far next to a port a click still counts
WIRE_HIT_WIDTH = 12
PAD = 6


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
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
        )
        self._relayout()
        self.setToolTip(self._block_tooltip())

    def source_of(self, input_name: str) -> str | None:
        """``block.pin`` that drives the input pin, or ``None`` if it is not wired."""
        for src_block, src_pin, dst_block, dst_pin in self._canvas.wires() if self._canvas else ():
            if (dst_block, dst_pin) == (self.block_id, input_name):
                return f"{src_block}.{src_pin}"
        return None

    # -- geometry ---------------------------------------------------------

    def _relayout(self) -> None:
        count = max(len(self.input_pins), len(self.output_pins), 1)
        height = TITLE_HEIGHT + PAD + count * PIN_ROW + PAD
        self.setRect(0, 0, BLOCK_WIDTH, max(height, 70))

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

    def _pin_center_y(self, index: int, count: int) -> float:
        return TITLE_HEIGHT + PAD + index * PIN_ROW + PIN_ROW / 2

    def port_rect(self, pin_name: str, direction: PinDirection) -> QRectF:
        """Port rect in item coordinates."""
        pins = self.input_pins if direction is PinDirection.INPUT else self.output_pins
        index = next((i for i, pin in enumerate(pins) if pin.name == pin_name), None)
        if index is None:
            raise KeyError(f"block {self.block_id!r}: no {direction.value} pin {pin_name!r}")
        y = self._pin_center_y(index, len(pins)) - PORT / 2
        x = 0.0 if direction is PinDirection.INPUT else BLOCK_WIDTH - PORT
        return QRectF(x, y, PORT, PORT)

    def port_at(self, position: QPointF) -> tuple[str, PinDirection] | None:
        """The port at or right next to ``position`` (item coordinates)."""
        margin = PORT_MARGIN
        for direction, pins in (
            (PinDirection.INPUT, self.input_pins),
            (PinDirection.OUTPUT, self.output_pins),
        ):
            for pin in pins:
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
        self.setToolTip(self._block_tooltip())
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
        del widget  # unused
        rect = self.rect()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        palette = app_palette()

        title = QRectF(0, 0, rect.width(), TITLE_HEIGHT)
        painter.fillRect(title, title_background(palette, selected))
        font = QFont()
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QPen(palette.color(QPalette.ColorRole.ButtonText)))
        painter.drawText(
            title.adjusted(8, 0, -8, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            f"{self.type_name}  ·  {self.block_id}",
        )

        body = QRectF(0, TITLE_HEIGHT, rect.width(), rect.height() - TITLE_HEIGHT)
        painter.fillRect(body, body_background(palette))
        painter.setPen(QPen(border_color(palette), 1.0))
        painter.drawRect(rect.adjusted(0.5, 0.5, -0.5, -0.5))
        painter.drawLine(0, TITLE_HEIGHT, int(rect.width()), TITLE_HEIGHT)

        painter.setFont(QFont())
        painter.setPen(QPen(pin_label_color(palette)))
        for index, pin in enumerate(self.input_pins):
            y = self._pin_center_y(index, len(self.input_pins))
            painter.fillRect(
                QRectF(1.5, y - PORT / 2, PORT, PORT), input_pin_color(palette)
            )
            painter.drawText(
                QRectF(14, y - 10, rect.width() - 18, 20),
                Qt.AlignmentFlag.AlignVCenter,
                self._pin_label(PinDirection.INPUT, pin.name),
            )
        for index, pin in enumerate(self.output_pins):
            y = self._pin_center_y(index, len(self.output_pins))
            painter.fillRect(
                QRectF(BLOCK_WIDTH - PORT - 1.5, y - PORT / 2, PORT, PORT),
                output_pin_color(palette),
            )
            painter.drawText(
                QRectF(2, y - 10, BLOCK_WIDTH - PORT - 6, 20),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                self._pin_label(PinDirection.OUTPUT, pin.name),
            )

    def _pin_label(self, direction: PinDirection, pin_name: str) -> str:
        """``pin_name`` plus its live value, e.g. ``IN1 true`` or ``Q false``."""
        value = self._pin_values.get((direction, pin_name))
        if value is None:
            return pin_name
        return f"{pin_name} {format_pin_value(value)}"

    def _block_tooltip(self) -> str:
        """Tooltip text: block identity, pins with dtypes, and live values.

        Pins are painted inside the block item rather than being separate
        items, so the pin name / dtype / direction and the current live value
        are reported here instead of as per-pin hover tips.
        """
        lines = [f"{self.type_name} · {self.block_id}"]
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


class WireItem(QGraphicsLineItem):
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
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(-1)  # behind the blocks
        self.setToolTip(f"{src_block}.{src_pin} → {dst_block}.{dst_pin}")
        self.refresh_pen()

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.src_block, self.src_pin, self.dst_block, self.dst_pin)

    def shape(self) -> QPainterPath:
        """A wider area than the thin line, so that wires can be hit."""
        path = QPainterPath(self.line().p1())
        path.lineTo(self.line().p2())
        stroker = QPainterPathStroker()
        stroker.setWidth(WIRE_HIT_WIDTH)
        return stroker.createStroke(path)

    def boundingRect(self) -> QRectF:
        half = WIRE_HIT_WIDTH / 2
        line = QRectF(self.line().p1(), self.line().p2()).normalized()
        return line.adjusted(-half, -half, half, half)

    def refresh_pen(self) -> None:
        selected = self.isSelected()
        palette = app_palette()
        color = (
            palette.color(QPalette.ColorRole.Highlight)
            if selected
            else palette.color(QPalette.ColorRole.Mid)
        )
        width = 2.6 if selected else 1.6
        self.setPen(QPen(color, width))

    def itemChange(
        self, change: QGraphicsItem.GraphicsItemChange, value: Any
    ) -> Any:
        if change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            self.refresh_pen()
        return super().itemChange(change, value)
