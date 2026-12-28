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

import contextlib
from typing import Any

from PySide6.QtCore import (
    QLineF,
    QPointF,
    QRectF,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QDragEnterEvent,
    QDragMoveEvent,
    QDropEvent,
    QPainter,
    QPalette,
    QPen,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsScene,
    QGraphicsView,
    QWidget,
)

from input_automation.engine.block import Block
from input_automation.engine.pins import PinTypeError
from input_automation.engine.registry import default_registry
from input_automation.engine.wires import (
    DuplicateWireError,
    UnknownBlockError,
    UnknownPinError,
    WireGraph,
    WireGraphError,
    WireTypeError,
)
from input_automation.gui.items import BlockItem, WireItem
from input_automation.gui.palette import BLOCK_MIME, BlockPalette
from input_automation.gui.theme import (
    app_palette,
)
from input_automation.project.pins import PinDirection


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

    def mouseMoveEvent(self, event: Any) -> None:
        super().mouseMoveEvent(event)
        self._canvas._rewire_geometry()

    def mouseReleaseEvent(self, event: Any) -> None:
        super().mouseReleaseEvent(event)
        self._canvas._rewire_geometry()


class BlockCanvas(QGraphicsView):
    """The editing canvas: movable blocks, click-to-wire pins, drag-in from the palette."""

    graphChanged = Signal()
    selectionChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setViewport(_CanvasViewport(self))
        self._scene = _CanvasScene(self)
        self._scene.setSceneRect(QRectF(-2000, -2000, 4000, 4000))
        self.setScene(self._scene)
        self.setAcceptDrops(True)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setMinimumSize(640, 480)

        self._palette: BlockPalette | None = None
        self._items: dict[str, BlockItem] = {}
        self._wires: dict[tuple[str, str, str, str], WireItem] = {}
        self._wiring: tuple[str, str] | None = None
        self._rewire: WireItem | None = None
        self._rubber: QGraphicsLineItem | None = None
        self._auto_pos = QPointF(40, 40)
        self._scene.selectionChanged.connect(self._on_selection_changed)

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
            n = 1
            while f"{type_name}{n}" in self._items:
                n += 1
            block_id = f"{type_name}{n}"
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
        if pos is None:
            pos = self._auto_pos
            self._auto_pos = QPointF(self._auto_pos.x() + 28, self._auto_pos.y() + 28)
        item.setPos(pos)
        self._scene.addItem(item)
        self._items[block_id] = item
        self.graphChanged.emit()
        return item

    def remove_block(self, block_id: str) -> None:
        item = self.block_item(block_id)
        for key in [k for k in self._wires if k[0] == block_id or k[2] == block_id]:
            self._remove_wire(key)
        self._scene.removeItem(item)
        del self._items[block_id]
        self.graphChanged.emit()

    def clear(self) -> None:
        self._cancel_wiring()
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
        if src_pin_obj.dtype is not dst_pin_obj.dtype:
            raise WireTypeError(
                f"wire: pin type mismatch {src_block!r}.{src_pin!r} "
                f"({src_pin_obj.dtype.value}) -> {dst_block!r}.{dst_pin!r} "
                f"({dst_pin_obj.dtype.value})"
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
        self.graphChanged.emit()
        return wire

    def _remove_wire(self, key: tuple[str, str, str, str]) -> None:
        wire = self._wires.pop(key, None)
        if wire is not None:
            self._scene.removeItem(wire)
            self.graphChanged.emit()

    def _cancel_rewire(self) -> None:
        self._rewire = None

    def _attach_rewire(self, hit: tuple[str, str, PinDirection]) -> None:
        """Reattach the rewire-pending wire to the clicked port.

        An output click re-sources the wire; an input click re-targets it.
        Conflicts (same block, duplicate wire, type mismatch) are refused.
        """
        block_id, pin_name, direction = hit
        wire = self._rewire
        self._cancel_rewire()
        if wire is None or wire.scene() is None:
            return
        if direction is PinDirection.OUTPUT:
            if block_id == wire.src_block:
                return
            self._rewire_endpoint(wire, src_block=block_id, src_pin=pin_name)
        elif direction is PinDirection.INPUT:
            if block_id == wire.dst_block:
                return
            self._rewire_endpoint(wire, dst_block=block_id, dst_pin=pin_name)

    def _rewire_endpoint(
        self,
        wire: WireItem,
        src_block: str | None = None,
        src_pin: str | None = None,
        dst_block: str | None = None,
        dst_pin: str | None = None,
    ) -> None:
        """Move one endpoint of ``wire``; restore the old wire on conflict."""
        old_key = (wire.src_block, wire.src_pin, wire.dst_block, wire.dst_pin)
        new_key = (
            src_block if src_block is not None else wire.src_block,
            src_pin if src_pin is not None else wire.src_pin,
            dst_block if dst_block is not None else wire.dst_block,
            dst_pin if dst_pin is not None else wire.dst_pin,
        )
        if new_key == old_key:
            return
        self._remove_wire(old_key)
        try:
            new_wire = self.add_wire(*new_key)
        except WireGraphError:
            # duplicate or type mismatch: put the original wire back
            self.add_wire(*old_key)
        else:
            new_wire.setSelected(True)

    def has_wire(self, src_block: str, src_pin: str, dst_block: str, dst_pin: str) -> bool:
        return (src_block, src_pin, dst_block, dst_pin) in self._wires

    def wires(self) -> list[tuple[str, str, str, str]]:
        return list(self._wires)

    # -- interaction ------------------------------------------------------

    def ports_at(self, scene_pos: QPointF) -> list[tuple[str, str, PinDirection]]:
        found: list[tuple[str, str, PinDirection]] = []
        for item in self._scene.items(scene_pos):
            if not isinstance(item, BlockItem):
                continue
            item_pos = item.mapFromScene(scene_pos)
            for direction in (PinDirection.INPUT, PinDirection.OUTPUT):
                pins = item.input_pins if direction is PinDirection.INPUT else item.output_pins
                for _index, pin in enumerate(pins):
                    if item.port_rect(pin.name, direction).contains(item_pos):
                        found.append((item.block_id, pin.name, direction))
        return found

    def _start_wiring(self, src_block: str, src_pin: str) -> None:
        self._wiring = (src_block, src_pin)
        item = self._items[src_block]
        start = item.port_scene_pos(src_pin, PinDirection.OUTPUT)
        rubber = QGraphicsLineItem(QLineF(start, start))
        rubber.setPen(
            QPen(app_palette().color(QPalette.ColorRole.Highlight), 1.6, Qt.PenStyle.DashLine)
        )
        rubber.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, False)
        self._scene.addItem(rubber)
        self._rubber = rubber

    def _cancel_wiring(self) -> None:
        self._wiring = None
        if self._rubber is not None:
            self._scene.removeItem(self._rubber)
            self._rubber = None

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
                self.add_block(type_name, pos=self.mapToScene(event.position().toPoint()))
            event.acceptProposedAction()
        else:
            super().dropEvent(event)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        scene_pos = self.mapToScene(event.pos())
        hits = self.ports_at(scene_pos)
        if self._rewire is not None and hits:
            # A wire awaits reattachment: an output port re-sources it, an
            # input port re-targets it; conflicts are silently refused.
            self._attach_rewire(hits[0])
            return
        self._cancel_rewire()
        wire_items = [
            item
            for item in self._scene.items(scene_pos)
            if isinstance(item, WireItem)
        ]
        if wire_items:
            self._cancel_wiring()
            wire = wire_items[0]
            wire.setSelected(True)
            self._rewire = wire
            return
        if hits:
            block_id, pin_name, direction = hits[0]
            if direction is PinDirection.OUTPUT:
                if self._wiring == (block_id, pin_name):
                    self._cancel_wiring()
                else:
                    self._start_wiring(block_id, pin_name)
                return
            if direction is PinDirection.INPUT and self._wiring is not None:
                src_block, src_pin = self._wiring
                if src_block != block_id:
                    with contextlib.suppress(WireGraphError):
                        # duplicate or type mismatch: silently refuse
                        self.add_wire(src_block, src_pin, block_id, pin_name)
                self._cancel_wiring()
                return
            self._cancel_wiring()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:
        if self._wiring is not None and self._rubber is not None:
            item = self._items[self._wiring[0]]
            start = item.port_scene_pos(self._wiring[1], PinDirection.OUTPUT)
            self._rubber.setLine(QLineF(start, self.mapToScene(event.pos())))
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

    def mouseReleaseEvent(self, event: Any) -> None:
        if self._wiring is not None:
            hits = self.ports_at(self.mapToScene(event.pos()))
            target = self._wiring_target(hits, self._wiring[0])
            if target is not None:
                src_block, src_pin = self._wiring
                with contextlib.suppress(WireGraphError):
                    # duplicate or type mismatch: silently refuse
                    self.add_wire(src_block, src_pin, *target)
            self._cancel_wiring()
            return
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self._delete_selected()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_wiring()
            self._cancel_rewire()
            return
        super().keyPressEvent(event)

    def _delete_selected(self) -> None:
        for item in list(self._scene.selectedItems()):
            if isinstance(item, WireItem):
                key = (item.src_block, item.src_pin, item.dst_block, item.dst_pin)
                if key in self._wires:
                    self._remove_wire(key)
            elif isinstance(item, BlockItem):
                self.remove_block(item.block_id)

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
            item.update()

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

    def from_graph(self, graph: WireGraph) -> None:
        """Paint ``graph`` onto the canvas (layers on top of the current scene)."""
        self.clear()
        order = graph.topological_order()  # WireCycleError propagates
        depth: dict[str, int] = {}
        for block_id in order:
            block = graph.block(block_id)
            preds = graph.predecessors(block_id)
            depth[block_id] = 0 if not preds else 1 + max(depth[p] for p in preds)
        columns: dict[int, list[str]] = {}
        for block_id in order:
            columns.setdefault(depth[block_id], []).append(block_id)
        x = 40
        for depth_level in sorted(columns):
            y = 40
            for block_id in columns[depth_level]:
                block = graph.block(block_id)
                parameters = {
                    name: pin.value
                    for name, pin in block.inputs.items()
                    if pin.value is not None
                }
                self.add_block(block.type_name, block_id, QPointF(x, y), parameters)
                y += 140
            x += 220
        for wire in graph.wires():
            self.add_wire(wire.src_block, wire.src_pin, wire.dst_block, wire.dst_pin)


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
