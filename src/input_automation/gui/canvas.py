"""SPS function-block diagram canvas (T11).

``BlockCanvas`` is a :class:`PySide6.QtWidgets.QGraphicsView` over a scene of
movable :class:`BlockItem`s and :class:`WireItem`s. A :class:`BlockPalette`
lists every block type registered in the engine's default registry and drags
them onto the canvas.

The canvas layer is Qt-only; the engine stays pure Python. :meth:`BlockCanvas.to_graph`
builds an engine :class:`~input_automation.engine.wires.WireGraph` from the
scene (validating blocks, pins and dtypes), and :meth:`BlockCanvas.from_graph`
paints an engine graph onto the scene, so a diagram round-trips through the
headless engine without opening any device or showing a window.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from PySide6.QtCore import (
    QLineF,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSizeF,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QContextMenuEvent,
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QPainter,
    QPen,
    QResizeEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsScene,
    QGraphicsView,
    QWidget,
)

from input_automation.engine.block import Block
from input_automation.engine.pins import Pin, PinTypeError
from input_automation.engine.registry import default_registry
from input_automation.engine.wires import (
    DuplicateWireError,
    InputAlreadyDrivenError,
    UnknownBlockError,
    UnknownPinError,
    WireCycleError,
    WireGraph,
    WireGraphError,
    WireTypeError,
)
from input_automation.gui import icons
from input_automation.gui.descriptions import block_name, pin_title
from input_automation.gui.items import (
    BLOCK_WIDTH,
    PORT,
    PORT_MARGIN,
    TITLE_HEIGHT,
    BlockItem,
    CurveItem,
    WireItem,
)
from input_automation.gui.palette import BLOCK_MIME, BlockPalette
from input_automation.gui.theme import colors
from input_automation.gui.widgets import ZoomBar
from input_automation.project.pins import PinDirection, PinDType, can_connect

COLUMN_WIDTH = 260  # spacing of automatically placed blocks
ROW_HEIGHT = 200
# What pins carry, in words for messages.
_KINDS = {
    PinDType.BOOL: "on or off",
    PinDType.INT: "a whole number",
    PinDType.FLOAT: "a number",
    PinDType.STRING: "text",
}
GRID = 20  # distance of the background dots; blocks snap to half of it


class BlockState(NamedTuple):
    block_id: str
    type_name: str
    position: tuple[float, float]
    parameters: tuple[tuple[str, Any], ...]


class DiagramState(NamedTuple):
    """Everything that makes up a diagram, to compare and restore."""

    blocks: tuple[BlockState, ...]
    wires: tuple[tuple[str, str, str, str], ...]


def _snapped(position: QPointF) -> QPointF:
    step = GRID / 2
    return QPointF(round(position.x() / step) * step, round(position.y() / step) * step)


class _CanvasScene(QGraphicsScene):
    """Scene that keeps wire geometry in sync while blocks are moved.

    Qt never delivers ``ItemPositionHasChanged`` for programmatic
    ``setPos()`` or for interactive drags, so wires would freeze in place
    when a block moves (the "freeze when moved" bug). ``BlockItem.setPos``
    covers programmatic moves; this scene covers interactive drags, which
    Qt drives from C++ and therefore bypasses Python ``setPos`` overrides.
    """

    def __init__(self, canvas: BlockCanvas) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._positions: dict[str, QPointF] = {}

    def mousePressEvent(self, event: Any) -> None:
        self._positions = self._canvas.positions()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        super().mouseMoveEvent(event)
        self._canvas._rewire_geometry()

    def mouseReleaseEvent(self, event: Any) -> None:
        super().mouseReleaseEvent(event)
        for block_id, position in self._canvas.positions().items():
            if position != self._positions.get(block_id, position):
                self._canvas.block_item(block_id).setPos(_snapped(position))
        self._canvas._rewire_geometry()
        if self._positions and self._positions != self._canvas.positions():
            self._canvas.layoutChanged.emit()
        self._positions = {}


class BlockCanvas(QGraphicsView):
    """The editing canvas: movable blocks, click-to-wire pins, drag-in from the palette."""

    graphChanged = Signal()  # blocks, wires or parameters
    layoutChanged = Signal()  # only block positions
    wiringRefused = Signal(str)  # reason why a wire was not drawn
    selectionChanged = Signal()
    menuRequested = Signal(QPoint)  # right click, at this place on the screen

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setViewport(_CanvasViewport(self))
        self._scene = _CanvasScene(self)
        self._scene.setSceneRect(QRectF(-2000, -2000, 4000, 4000))
        self.setScene(self._scene)
        self.setAcceptDrops(True)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMinimumSize(320, 240)
        self.setDragMode(QGraphicsView.DragMode.RubberBandDrag)
        # Panning works by scrolling or with the middle button.
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setMouseTracking(True)  # the loose wire end follows the mouse
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

        self._palette: BlockPalette | None = None
        self._items: dict[str, BlockItem] = {}
        self._wires: dict[tuple[str, str, str, str], WireItem] = {}
        self._wiring: tuple[str, str] | None = None
        self._rewire: WireItem | None = None
        self._rubber: CurveItem | None = None
        self._auto_pos = QPointF(40, 40)
        self._live = False
        self._pan_from: QPoint | None = None
        self._scene.selectionChanged.connect(self._on_selection_changed)
        self._zoom_bar = ZoomBar(self)
        self._zoom_bar.zoom_in.connect(lambda: self.zoom(1.25))
        self._zoom_bar.zoom_out.connect(lambda: self.zoom(0.8))
        self._zoom_bar.reset.connect(self.original_size)
        self._zoom_bar.fit.connect(self.show_all)

    # -- view -------------------------------------------------------------

    def zoom(self, factor: float) -> None:
        """Enlarge the view by ``factor``, within reason."""
        factor = min(max(self.transform().m11() * factor, 0.25), 3.0) / self.transform().m11()
        self.scale(factor, factor)
        self._zoom_bar.set_zoom(self.transform().m11())

    def original_size(self) -> None:
        self.zoom(1 / self.transform().m11())

    def show_all(self) -> None:
        """Fit the whole diagram into the view, but do not magnify it."""
        if not self._items:
            return
        area = self._scene.itemsBoundingRect().adjusted(-24, -24, 24, 24)
        size = self.viewport().size()
        wanted = min(size.width() / area.width(), size.height() / area.height(), 1.0)
        self.zoom(wanted / self.transform().m11())
        self.centerOn(area.center())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._zoom_bar.adjustSize()
        corner = self.rect().bottomRight() - self._zoom_bar.rect().bottomRight()
        self._zoom_bar.move(corner - QPoint(16, 16))

    def drawBackground(self, painter: QPainter, rect: QRectF | QRect) -> None:
        c = colors()
        painter.fillRect(rect, c.canvas)
        if self.transform().m11() > 0.4:
            painter.setPen(QPen(c.grid, 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            left, top = (int(v // GRID) * GRID for v in (rect.left(), rect.top()))
            painter.drawPoints(
                [
                    QPointF(x, y)
                    for x in range(left, int(rect.right()) + 1, GRID)
                    for y in range(top, int(rect.bottom()) + 1, GRID)
                ]
            )
        if not self._items:
            self._paint_welcome(painter)

    def _paint_welcome(self, painter: QPainter) -> None:
        c = colors()
        painter.save()
        painter.resetTransform()
        middle = QPointF(self.viewport().rect().center())
        icons.render(painter, "blocks", QRectF(middle.x() - 40, middle.y() - 120, 80, 80), c.dim)
        for text, size, color, y in (
            ("Build Your Automation", 1.6, c.text, -20),
            ("Drag blocks here from the left, or double-click them.", 1.0, c.dim, 20),
            ("Then connect outputs to inputs and press Run.", 1.0, c.dim, 44),
        ):
            font = self.font()
            font.setPointSizeF(font.pointSizeF() * size)
            font.setBold(size > 1)
            painter.setFont(font)
            painter.setPen(color)
            line = QRectF(0, middle.y() + y, self.viewport().width(), 32)
            painter.drawText(line, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    # -- palette ----------------------------------------------------------

    def set_palette(self, palette: BlockPalette) -> None:
        self._palette = palette

    # -- blocks -----------------------------------------------------------

    def block_ids(self) -> list[str]:
        return list(self._items)

    def block_item(self, block_id: str) -> BlockItem:
        try:
            return self._items[block_id]
        except KeyError:
            raise UnknownBlockError(f"unknown block {block_id!r}") from None

    def block_items(self) -> list[BlockItem]:
        return list(self._items.values())

    def positions(self) -> dict[str, QPointF]:
        """Where every block is."""
        return {block_id: item.pos() for block_id, item in self._items.items()}

    def has_block(self, block_id: str) -> bool:
        return block_id in self._items

    def selected_block(self) -> BlockItem | None:
        """Return the single selected block, or ``None`` if none/multiple are selected."""
        selected = [it for it in self._scene.selectedItems() if isinstance(it, BlockItem)]
        return selected[0] if len(selected) == 1 else None

    def _on_selection_changed(self) -> None:
        self.selectionChanged.emit()

    def add_block(
        self,
        type_name: str,
        block_id: str | None = None,
        pos: QPointF | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> BlockItem:
        """Create a block item of registered ``type_name`` (unique id if omitted).

        ``parameters`` are editable parameter values (e.g. a TON block's ``PT``)
        that are applied to the block's input pins when the canvas is exported
        to an engine :class:`~input_automation.engine.wires.WireGraph`.
        """
        if block_id is None:
            block_id = self.free_id(type_name)
        if block_id in self._items:
            raise UnknownBlockError(f"block {block_id!r} already on canvas")
        block: Block = default_registry.create(type_name, block_id)
        item = BlockItem(
            block_id,
            type_name,
            tuple(block.inputs.values()),
            tuple(block.outputs.values()),
            parameters=parameters,
        )
        item._canvas = self
        first = not self._items
        if pos is None:
            pos = self._auto_pos
            self._auto_pos = pos + QPointF(COLUMN_WIDTH, 0)
            if self._auto_pos.x() > 4 * COLUMN_WIDTH:
                self._auto_pos = QPointF(40, pos.y() + ROW_HEIGHT)
        item.setPos(pos)
        self._scene.addItem(item)
        self._items[block_id] = item
        if first:
            self.viewport().update()  # the welcome text goes away
        self.graphChanged.emit()
        return item

    def free_id(self, type_name: str, wanted: str | None = None) -> str:
        """An unused id: ``wanted`` if possible, else that or the type with a number."""
        if wanted is not None and wanted not in self._items:
            return wanted
        base = type_name
        if wanted is not None and wanted.rstrip("0123456789") != type_name:
            base = re.sub(r"_\d+$", "", wanted) + "_"
        n = 2 if base.endswith("_") else 1
        while f"{base}{n}" in self._items:
            n += 1
        return f"{base}{n}"

    def free_positions(self, wanted: Mapping[str, QPointF]) -> dict[str, QPointF]:
        """Move a group of blocks so that it is visible and covers no other block."""
        area = QRectF()
        for position in wanted.values():
            area |= QRectF(position, QSizeF(BLOCK_WIDTH, 100))
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        shift = QPointF(0, 0)
        if not visible.intersects(area):
            shift = _snapped(visible.center() - area.center())
        taken = {(item.pos().x(), item.pos().y()) for item in self._items.values()}
        while any(((p + shift).x(), (p + shift).y()) in taken for p in wanted.values()):
            shift += QPointF(GRID, GRID)
        return {block_id: position + shift for block_id, position in wanted.items()}

    def selected_block_ids(self) -> list[str]:
        return [block_id for block_id, item in self._items.items() if item.isSelected()]

    def has_selection(self) -> bool:
        """Whether anything is selected, blocks or wires."""
        return bool(self._scene.selectedItems())

    def select_blocks(self, block_ids: Iterable[str]) -> None:
        """Select exactly these blocks."""
        self._scene.clearSelection()
        for block_id in block_ids:
            self.block_item(block_id).setSelected(True)

    # -- undo -------------------------------------------------------------

    def state(self) -> DiagramState:
        blocks = (
            BlockState(
                item.block_id,
                item.type_name,
                (item.pos().x(), item.pos().y()),
                tuple(sorted(item.parameters.items())),
            )
            for item in self._items.values()
        )
        return DiagramState(tuple(blocks), tuple(self._wires))

    def restore(self, state: DiagramState) -> None:
        """Bring the diagram back into an earlier state; keep view and selection."""

        def logic(state: DiagramState) -> DiagramState:
            return state._replace(blocks=tuple(b._replace(position=(0, 0)) for b in state.blocks))

        if logic(state) == logic(self.state()):  # moved only: the engine may go on
            for block in state.blocks:
                self._items[block.block_id].setPos(QPointF(*block.position))
            self.layoutChanged.emit()
            return
        selected = set(self.selected_block_ids())
        self.blockSignals(True)
        try:
            self.clear()
            for block in state.blocks:
                self.add_block(
                    block.type_name,
                    block.block_id,
                    QPointF(*block.position),
                    dict(block.parameters),
                )
            for wire in state.wires:
                self.add_wire(*wire)
            self.select_blocks(selected & self._items.keys())
        finally:
            self.blockSignals(False)
        self.selectionChanged.emit()
        self.graphChanged.emit()

    def add_block_in_view(self, type_name: str) -> None:
        """Add a block near the middle of what is visible, not on top of another."""
        position = _snapped(
            self.mapToScene(self.viewport().rect().center()) - QPointF(BLOCK_WIDTH / 2, 60)
        )
        while any(item.pos() == position for item in self._items.values()):
            position += QPointF(GRID, GRID)
        self._select_only(self.add_block(type_name, pos=position))

    def rename_block(self, block_id: str, name: str) -> None:
        """Give a block another id. Raise :class:`WireGraphError` if it is not usable."""
        item = self.block_item(block_id)
        new_id = "_".join(name.split())
        if new_id == block_id:
            return
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", new_id):
            raise WireGraphError("a name has letters, digits and spaces, and starts with a letter")
        if new_id in self._items:
            raise WireGraphError(f"there is already a block named {new_id}")
        wires = list(self._wires)
        for key in wires:
            if block_id in (key[0], key[2]):
                self._remove_wire(key)
        self._items = {new_id if key == block_id else key: it for key, it in self._items.items()}
        item.block_id = new_id
        for src, src_pin, dst, dst_pin in wires:
            if block_id in (src, dst):
                src, dst = (new_id if it == block_id else it for it in (src, dst))
                self.add_wire(src, src_pin, dst, dst_pin)
        item.refresh_tooltip()
        item.update()
        self.graphChanged.emit()

    def parameters_changed(self) -> None:
        """Show edited parameters on the blocks."""
        for item in self._items.values():
            item.relayout()
        self._rewire_geometry()
        self.graphChanged.emit()

    def remove_block(self, block_id: str) -> None:
        item = self.block_item(block_id)
        self._cancel_wiring()
        self._cancel_rewire()
        for key in [k for k in self._wires if k[0] == block_id or k[2] == block_id]:
            self._remove_wire(key)
        self._scene.removeItem(item)
        del self._items[block_id]
        self.graphChanged.emit()

    def clear(self) -> None:
        self._cancel_wiring()
        self._cancel_rewire()
        self._scene.clear()
        self._items.clear()
        self._wires.clear()
        self._auto_pos = QPointF(40, 40)
        self.graphChanged.emit()

    # -- wires ------------------------------------------------------------

    def add_wire(
        self,
        src_block: str,
        src_pin: str,
        dst_block: str,
        dst_pin: str,
    ) -> WireItem:
        """Connect ``src_block.src_pin`` to ``dst_block.dst_pin``.

        Validate endpoints and dtype; raise engine errors on conflict.
        """
        key = (src_block, src_pin, dst_block, dst_pin)
        if key in self._wires:
            raise DuplicateWireError(
                f"wire {src_block!r}.{src_pin!r} -> {dst_block!r}.{dst_pin!r} already exists"
            )
        try:
            src_item = self.block_item(src_block)
            dst_item = self.block_item(dst_block)
            src_pin_obj = src_item.output_pin(src_pin)
            dst_pin_obj = dst_item.input_pin(dst_pin)
        except KeyError as exc:
            raise UnknownPinError(str(exc)) from None
        if not can_connect(src_pin_obj.dtype, dst_pin_obj.dtype):
            raise WireTypeError(
                f"wire: pin type mismatch {src_block!r}.{src_pin!r} "
                f"({src_pin_obj.dtype.value}) -> {dst_block!r}.{dst_pin!r} "
                f"({dst_pin_obj.dtype.value})"
            )
        driver = next((k for k in self._wires if k[2:] == (dst_block, dst_pin)), None)
        if driver is not None:
            raise InputAlreadyDrivenError(
                f"input {dst_block}.{dst_pin} is already wired to {driver[0]}.{driver[1]}; "
                "delete that wire first"
            )
        wire = WireItem(src_block, src_pin, dst_block, dst_pin)
        wire.setLine(
            QLineF(
                src_item.port_scene_pos(src_pin, PinDirection.OUTPUT),
                dst_item.port_scene_pos(dst_pin, PinDirection.INPUT),
            )
        )
        self._scene.addItem(wire)
        self._wires[key] = wire
        self._wiring_changed(key)
        self.graphChanged.emit()
        return wire

    def _remove_wire(self, key: tuple[str, str, str, str]) -> None:
        wire = self._wires.pop(key, None)
        if wire is not None:
            self._scene.removeItem(wire)
            self._wiring_changed(key)
            self.graphChanged.emit()

    def _wiring_changed(self, key: tuple[str, str, str, str]) -> None:
        """Let both ends of a new or removed wire show it."""
        for block_id in (key[0], key[2]):
            self._items[block_id].relayout()
        self._rewire_geometry()

    def wired_pins(self, block_id: str) -> set[tuple[PinDirection, str]]:
        """The pins of a block that have a wire."""
        found = {(PinDirection.OUTPUT, key[1]) for key in self._wires if key[0] == block_id}
        return found | {(PinDirection.INPUT, key[3]) for key in self._wires if key[2] == block_id}

    def accepts_wire(self, block_id: str, pin: Pin, direction: PinDirection) -> bool:
        """Whether the wire being drawn could end at this pin."""
        if self._wiring is None or direction is not PinDirection.INPUT:
            return False
        source, source_pin = self._wiring
        return (
            block_id != source
            and can_connect(self._items[source].output_pin(source_pin).dtype, pin.dtype)
            and (direction, pin.name) not in self.wired_pins(block_id)
            and not self._leads_to(block_id, source)
        )

    def _connect(self, src_block: str, src_pin: str, dst_block: str, dst_pin: str) -> bool:
        """Add a wire the user drew; tell them if it is not possible."""
        try:
            if self._leads_to(dst_block, src_block):
                raise WireCycleError(
                    f"this would be a loop: {self._name(src_block)} already depends on "
                    f"{self._name(dst_block)}"
                )
            if (PinDirection.INPUT, dst_pin) in self.wired_pins(dst_block):
                raise InputAlreadyDrivenError(
                    f"“{self._pin_name(dst_block, dst_pin)}” of {self._name(dst_block)} already "
                    "has a wire; delete that wire first"
                )
            source = self._items[src_block].output_pin(src_pin)
            target = self._items[dst_block].input_pin(dst_pin)
            if not can_connect(source.dtype, target.dtype):
                raise WireTypeError(
                    f"“{self._pin_name(src_block, src_pin)}” gives {_KINDS[source.dtype]}, but "
                    f"“{self._pin_name(dst_block, dst_pin)}” needs {_KINDS[target.dtype]}"
                )
            self.add_wire(src_block, src_pin, dst_block, dst_pin)
        except WireGraphError as exc:
            self.wiringRefused.emit(str(exc))
            return False
        return True

    def _name(self, block_id: str) -> str:
        return block_name(self._items[block_id].type_name, block_id)

    def _pin_name(self, block_id: str, pin_name: str) -> str:
        return pin_title(self._items[block_id].type_name, pin_name)

    def _leads_to(self, start: str, target: str) -> bool:
        """Whether signals from block ``start`` reach block ``target``."""
        reached, pending = {start}, [start]
        while pending:
            block_id = pending.pop()
            for src, _src_pin, dst, _dst_pin in self._wires:
                if src == block_id and dst not in reached:
                    reached.add(dst)
                    pending.append(dst)
        return target in reached

    def _cancel_rewire(self) -> None:
        self._rewire = None

    def _attach_rewire(self, block_id: str, pin_name: str, direction: PinDirection) -> bool:
        """Move the end of the selected wire to the clicked port.

        An output re-sources the wire, an input re-targets it. Return whether
        there was anything to do: clicking the end it already has is not.
        """
        wire = self._rewire
        self._cancel_rewire()
        if wire is None:
            return False
        old = wire.key
        if direction is PinDirection.OUTPUT:
            new = (block_id, pin_name, *old[2:])
        else:
            new = (*old[:2], block_id, pin_name)
        if new == old:
            return False
        self._remove_wire(old)
        if self._connect(*new):
            self._select_only(self._wires[new])
        else:
            self.add_wire(*old)
        return True

    def _select_only(self, item: QGraphicsItem) -> None:
        self._scene.clearSelection()
        item.setSelected(True)

    def has_wire(self, src_block: str, src_pin: str, dst_block: str, dst_pin: str) -> bool:
        return (src_block, src_pin, dst_block, dst_pin) in self._wires

    def wires(self) -> list[tuple[str, str, str, str]]:
        return list(self._wires)

    # -- interaction ------------------------------------------------------

    def ports_at(self, scene_pos: QPointF) -> list[tuple[str, str, PinDirection]]:
        """Ports at or right next to ``scene_pos``, topmost block first."""
        reach = PORT_MARGIN + PORT / 2  # ports stick out of their block
        margin = QPointF(reach, reach)
        found: list[tuple[str, str, PinDirection]] = []
        for item in self._scene.items(QRectF(scene_pos - margin, scene_pos + margin)):
            if isinstance(item, BlockItem):
                port = item.port_at(item.mapFromScene(scene_pos))
                if port is not None:
                    found.append((item.block_id, *port))
        return found

    def _start_wiring(self, src_block: str, src_pin: str) -> None:
        self._cancel_wiring()
        self._wiring = (src_block, src_pin)
        item = self._items[src_block]
        start = item.port_scene_pos(src_pin, PinDirection.OUTPUT)
        rubber = CurveItem(QLineF(start, start))
        rubber.setPen(QPen(colors().accent, 2.5))
        rubber.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        self._scene.addItem(rubber)
        self._rubber = rubber
        self._scene.update()  # highlights the pins that fit

    def _cancel_wiring(self) -> None:
        self._wiring = None
        if self._rubber is not None:
            self._scene.removeItem(self._rubber)
            self._rubber = None
            self._scene.update()

    def dragEnterEvent(self, event: Any) -> None:
        if event.mimeData().hasFormat(BLOCK_MIME):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event: Any) -> None:
        if event.mimeData().hasFormat(BLOCK_MIME):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event: Any) -> None:
        mime = event.mimeData()
        if mime.hasFormat(BLOCK_MIME):
            data = mime.data(BLOCK_MIME)
            type_name = data.data().decode("utf-8") if not data.isEmpty() else ""
            if type_name and default_registry.has(type_name):
                middle = QPointF(BLOCK_WIDTH / 2, TITLE_HEIGHT / 2)
                position = self.mapToScene(event.position().toPoint()) - middle
                self._select_only(self.add_block(type_name, pos=_snapped(position)))
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_from = event.position().toPoint()
            self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        scene_pos = self.mapToScene(event.position().toPoint())
        hits = self.ports_at(scene_pos)
        if hits and self._attach_rewire(*hits[0]):
            return
        self._cancel_rewire()
        if self._wiring is not None:  # second click: finish the wire
            self._finish_wiring(hits)
            return
        if hits and hits[0][2] is PinDirection.OUTPUT:
            self._start_wiring(*hits[0][:2])
            return
        topmost = next(iter(self._scene.items(scene_pos)), None)
        if isinstance(topmost, WireItem):
            self._select_only(topmost)
            self._rewire = topmost
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self._pan_from is not None:
            here = event.position().toPoint()
            moved = here - self._pan_from
            self._pan_from = here
            for bar, distance in (
                (self.horizontalScrollBar(), moved.x()),
                (self.verticalScrollBar(), moved.y()),
            ):
                bar.setValue(bar.value() - distance)
            return
        if self._wiring is not None and self._rubber is not None:
            item = self._items[self._wiring[0]]
            start = item.port_scene_pos(self._wiring[1], PinDirection.OUTPUT)
            self._rubber.setLine(QLineF(start, self.mapToScene(event.position().toPoint())))
            return
        super().mouseMoveEvent(event)

    def _wiring_target(
        self, hits: list[tuple[str, str, PinDirection]], src_block: str
    ) -> tuple[str, str] | None:
        """First input-port hit on a block other than the wiring source.

        ``ports_at`` returns ports in scene stacking order, so the topmost
        hit may be an output port or the source block's own input — neither
        can receive a new wire. Searching all hits keeps a drag released
        over a cluster of ports from being silently dropped ("line won't
        attach to the tile").
        """
        for block_id, pin_name, direction in hits:
            if direction is PinDirection.INPUT and block_id != src_block:
                return block_id, pin_name
        return None

    def _finish_wiring(self, hits: list[tuple[str, str, PinDirection]]) -> None:
        """Wire the pending output to the port among ``hits``, if there is one."""
        assert self._wiring is not None
        src_block, src_pin = self._wiring
        target = self._wiring_target(hits, src_block)
        self._cancel_wiring()
        if target is not None:
            self._connect(src_block, src_pin, *target)
        elif any(direction is PinDirection.INPUT for _block, _pin, direction in hits):
            self.wiringRefused.emit("a block cannot be wired to itself")

    def mouseReleaseEvent(self, event: Any) -> None:
        if self._pan_from is not None:
            self._pan_from = None
            self.viewport().unsetCursor()
            return
        if self._wiring is None:
            super().mouseReleaseEvent(event)
            return
        hits = self.ports_at(self.mapToScene(event.position().toPoint()))
        on_source = (*self._wiring, PinDirection.OUTPUT) in hits
        if on_source and self._wiring_target(hits, self._wiring[0]) is None:
            return  # a click, not a drag: the next click picks the input
        self._finish_wiring(hits)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self._cancel_wiring()
        under = self._scene.items(self.mapToScene(event.pos()))
        if under and not under[0].isSelected():
            self._select_only(under[0])
        self.menuRequested.emit(event.globalPos())

    def wheelEvent(self, event: Any) -> None:
        """Ctrl+wheel zooms."""
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().wheelEvent(event)
            return
        self.zoom(1.0015 ** event.angleDelta().y())
        event.accept()

    def refresh_theme(self) -> None:
        for wire in self._wires.values():
            wire.refresh_pen()
        self._scene.update()
        self.viewport().update()

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self.delete_selected()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_wiring()
            self._cancel_rewire()
            return
        super().keyPressEvent(event)

    def delete_selected(self) -> None:
        for item in list(self._scene.selectedItems()):
            if isinstance(item, WireItem):
                self._remove_wire(item.key)
            elif isinstance(item, BlockItem):
                self.remove_block(item.block_id)
        self._cancel_rewire()

    def _block_moved(self, block_item: BlockItem) -> None:
        del block_item  # recompute all wires; simple and robust
        self._rewire_geometry()

    def _rewire_geometry(self) -> None:
        for _key, wire in self._wires.items():
            src_item = self._items[wire.src_block]
            dst_item = self._items[wire.dst_block]
            wire.setLine(
                QLineF(
                    src_item.port_scene_pos(wire.src_pin, PinDirection.OUTPUT),
                    dst_item.port_scene_pos(wire.dst_pin, PinDirection.INPUT),
                )
            )

    # -- live pin values --------------------------------------------------

    def is_live(self) -> bool:
        return self._live

    def set_live(self, live: bool) -> None:
        """Show the values of the running engine, or the plain diagram."""
        self._live = live
        if not live:
            for wire in self._wires.values():
                wire.set_on(False)
        self.viewport().update()

    def refresh_pin_values(self, graph: WireGraph) -> None:
        """Write ``graph``'s current pin values onto the block items.

        Called after every scan cycle while the canvas runs so the painted
        pin values stay live. Blocks missing from ``graph`` keep their values.
        """
        for block_id, item in self._items.items():
            try:
                block = graph.block(block_id)
            except UnknownBlockError:
                continue
            values: dict[
                tuple[PinDirection, str], bool | int | float | str | None
            ] = {}
            for name, pin in block.inputs.items():
                values[(PinDirection.INPUT, name)] = pin.value
            for name, pin in block.outputs.items():
                values[(PinDirection.OUTPUT, name)] = pin.value
            item.set_pin_values(values)
        for wire in self._wires.values():
            source = self._items[wire.src_block]
            wire.set_on(self._live and source.pin_value(PinDirection.OUTPUT, wire.src_pin) is True)

    # -- engine round trip ------------------------------------------------

    def to_graph(self) -> WireGraph:
        """Build an engine :class:`WireGraph` from the canvas.

        Each block's editable :attr:`BlockItem.parameters` are applied to the
        engine block's input pins, so a parameter such as a TON block's ``PT``
        survives the round trip into the headless engine.
        """
        graph: WireGraph = WireGraph()
        for item in self._items.values():
            block = default_registry.create(item.type_name, item.block_id)
            for name, value in item.parameters.items():
                try:
                    pin = block.input(name)
                except KeyError:
                    raise UnknownPinError(
                        f"block {item.block_id!r}: unknown parameter {name!r}"
                    ) from None
                try:
                    pin.set(value)
                except PinTypeError as exc:
                    raise WireTypeError(str(exc)) from None
            graph.add_block(block)
        for key in self._wires:
            src_block, src_pin, dst_block, dst_pin = key
            graph.connect(src_block, src_pin, dst_block, dst_pin)
        return graph

    def from_graph(
        self, graph: WireGraph, positions: Mapping[str, tuple[float, float]] | None = None
    ) -> None:
        """Replace the current diagram with ``graph``.

        Blocks without an entry in ``positions`` are arranged in columns by
        their depth. Raise :class:`WireCycleError` (and change nothing) if the
        graph has a cycle.
        """
        order = graph.topological_order()
        self.clear()
        positions = positions or {}
        depth: dict[str, int] = {}
        next_y: dict[int, float] = {}
        for block_id in order:
            column = max((depth[p] + 1 for p in graph.predecessors(block_id)), default=0)
            depth[block_id] = column
            if block_id in positions:
                position = QPointF(*positions[block_id])
            else:
                position = QPointF(40 + column * COLUMN_WIDTH, next_y.get(column, 40))
            block = graph.block(block_id)
            parameters = {
                name: pin.value for name, pin in block.inputs.items() if pin.value is not None
            }
            item = self.add_block(block.type_name, block_id, position, parameters)
            next_y[column] = max(next_y.get(column, 40), item.sceneBoundingRect().bottom() + 40)
        for wire in graph.wires():
            self.add_wire(wire.src_block, wire.src_pin, wire.dst_block, wire.dst_pin)
        self.show_all()


class _CanvasViewport(QWidget):
    """Viewport that forwards drag-and-drop events to the canvas.

    A :class:`QGraphicsView` routes drag and drop events to its viewport
    (the widget under the cursor), not to the view itself. ``BlockCanvas``
    reimplements ``dragEnterEvent``/``dragMoveEvent``/``dropEvent``, so the
    viewport forwards them here; otherwise palette drops never reach the
    canvas.
    """

    def __init__(self, canvas: BlockCanvas) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        self._canvas.dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        self._canvas.dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._canvas.dropEvent(event)
