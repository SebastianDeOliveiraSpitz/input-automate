"""The list of block types to drag onto the canvas."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import (
    QByteArray,
    QMimeData,
    QModelIndex,
    QPersistentModelIndex,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from input_automation.engine.registry import default_registry
from input_automation.gui import icons
from input_automation.gui.descriptions import (
    BLOCK_DESCRIPTIONS,
    BLOCK_GROUPS,
    block_order,
    block_style,
)
from input_automation.gui.items import paint_icon_tile
from input_automation.gui.theme import colors

BLOCK_MIME = "application/x-input-automation-block"
TYPE_ROLE = Qt.ItemDataRole.UserRole  # the engine's name of a block type; None for headings


class _RowPainter(QStyledItemDelegate):
    """Paints headings, and blocks as icon, title and small PLC name."""

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        c = colors()
        rect = QRectF(option.rect)
        state = option.state
        title = str(index.data())
        type_name = index.data(TYPE_ROLE)
        font = option.font
        left = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        right = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if type_name is None:
            font.setPointSizeF(font.pointSizeF() * 0.85)
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(c.dim)
            painter.drawText(rect.adjusted(10, 10, -8, 0), left, title)
        else:
            if state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver):
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(c.control)
                painter.drawRoundedRect(rect.adjusted(0, 1, 0, -1), 8, 8)
            hue = c.hue(BLOCK_GROUPS[block_style(type_name).group])
            tile = QRectF(rect.left() + 8, rect.center().y() - 13, 26, 26)
            paint_icon_tile(painter, tile, type_name, hue)
            painter.setFont(font)
            painter.setPen(c.text)
            painter.drawText(rect.adjusted(44, 0, -8, 0), left, title)
            if type_name.casefold() != title.casefold() and len(type_name) <= 4:
                font.setPointSizeF(font.pointSizeF() * 0.8)
                painter.setFont(font)
                painter.setPen(c.dim)
                painter.drawText(rect.adjusted(44, 0, -10, 0), right, type_name)
        painter.restore()

    def sizeHint(
        self, option: QStyleOptionViewItem, index: QModelIndex | QPersistentModelIndex
    ) -> QSize:
        del option
        return QSize(120, 36 if index.data(TYPE_ROLE) else 34)


class BlockPalette(QListWidget):
    """The block types in the engine registry, grouped by purpose.

    Drag a block onto the canvas, or double-click it.
    """

    blockChosen = Signal(str)  # double-clicked block type

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setItemDelegate(_RowPainter(self))
        self.itemActivated.connect(self._activated)
        self._populate()

    def _populate(self) -> None:
        groups: dict[str, list[str]] = {group: [] for group in BLOCK_GROUPS}
        for type_name in default_registry.names():
            groups[block_style(type_name).group].append(type_name)
        for group, type_names in groups.items():
            if not type_names:
                continue
            heading = QListWidgetItem(group)
            heading.setFlags(Qt.ItemFlag.NoItemFlags)
            heading.setToolTip(f"{group} blocks")
            self.addItem(heading)
            for type_name in sorted(type_names, key=block_order):
                item = QListWidgetItem(block_style(type_name).title)
                item.setData(TYPE_ROLE, type_name)
                description = BLOCK_DESCRIPTIONS.get(type_name, "Function block.")
                item.setToolTip(f"{type_name}: {description}")
                self.addItem(item)

    def _activated(self, item: QListWidgetItem) -> None:
        if item.data(TYPE_ROLE):
            self.blockChosen.emit(item.data(TYPE_ROLE))

    def filter(self, text: str) -> None:
        """Show only blocks whose name, PLC name or description contains ``text``."""
        text = text.strip().casefold()
        heading: QListWidgetItem | None = None
        for index in range(self.count()):
            item = self.item(index)
            type_name = item.data(TYPE_ROLE)
            if type_name is None:
                heading = item
                heading.setHidden(True)
                continue
            found = text in f"{item.text()}\n{item.toolTip()}".casefold()
            item.setHidden(not found)
            if found and heading is not None:
                heading.setHidden(False)

    def mimeTypes(self) -> list[str]:
        return [BLOCK_MIME, "text/plain"]

    def mimeData(self, items: Sequence[QListWidgetItem]) -> QMimeData:
        mime = QMimeData()
        name = next((item.data(TYPE_ROLE) for item in items if item.data(TYPE_ROLE)), None)
        if name:
            mime.setData(BLOCK_MIME, QByteArray(name.encode("utf-8")))
            mime.setText(name)
        return mime

    def selected_block_type(self) -> str | None:
        item = self.currentItem()
        type_name = item.data(TYPE_ROLE) if item is not None else None
        return str(type_name) if type_name else None


class PaletteSidebar(QWidget):
    """The palette with a search field above it."""

    def __init__(self, palette: BlockPalette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search blocks")
        self.search.setClearButtonEnabled(True)
        self.search.setToolTip("Find a block by name, PLC name or description (Ctrl+F)")
        self.search.textChanged.connect(palette.filter)
        self._search_icon = self.search.addAction(
            icons.icon("search", colors().dim), QLineEdit.ActionPosition.LeadingPosition
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 6, 0)
        layout.setSpacing(4)
        layout.addWidget(self.search)
        layout.addWidget(palette)

    def refresh_theme(self) -> None:
        self._search_icon.setIcon(icons.icon("search", colors().dim))
