"""The list of block types to drag onto the canvas."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import (
    QByteArray,
    QMimeData,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QPalette,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QListWidgetItem,
    QWidget,
)

from input_automation.engine.registry import default_registry
from input_automation.gui.descriptions import BLOCK_DESCRIPTIONS
from input_automation.gui.theme import (
    app_palette,
)

BLOCK_MIME = "application/x-input-automation-block"


class BlockPalette(QListWidget):
    """Draggable list of the block types in the engine registry.

    Block types are grouped by category (Input, Output, Logic, Timer) with a
    non-draggable, non-selectable header item per category; within a category
    types are sorted alphabetically.
    """

    # Order of category headers in the palette (top to bottom). Categories
    # not listed here are appended alphabetically at the end.
    CATEGORY_ORDER: list[str] = ["Input", "Output", "Logic", "Timer"]

    # Item data role marking whether an item is a category header or a block
    # entry; used by refresh_theme() to re-apply the right colors.
    _ITEM_KIND_ROLE: int = Qt.ItemDataRole.UserRole + 1
    _KIND_HEADER = "header"
    _KIND_BLOCK = "block"

    # -- theme-aware colors (issue #20) -----------------------------------
    # All palette colors are derived from QApplication.palette() so the
    # header bars and block tints invert correctly when the light/dark theme
    # is switched. No saturated hardcoded category colors anymore.

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setSortingEnabled(False)  # we order by category, then by name
        # No style sheet for the items: it would keep Qt from painting their
        # background, leaving the light header text on a light list.
        self._populate()

    # -- population -------------------------------------------------------

    def _category(self, type_name: str) -> str:
        try:
            return getattr(default_registry.get(type_name), "category", "Logic")
        except KeyError:
            return "Logic"

    def _populate(self) -> None:
        by_category: dict[str, list[str]] = {}
        for type_name in default_registry.names():
            by_category.setdefault(self._category(type_name), []).append(type_name)
        for names in by_category.values():
            names.sort()
        for category in self.CATEGORY_ORDER:
            names = by_category.pop(category, [])
            if names:
                self._add_category_header(category)
                for type_name in names:
                    self._add_block_item(type_name, category)
        # Any leftover categories (none expected) appended last, alphabetically.
        for category in sorted(by_category):
            names = by_category[category]
            if names:
                self._add_category_header(category)
                for type_name in names:
                    self._add_block_item(type_name, category)

    def _add_category_header(self, category: str) -> None:
        item = QListWidgetItem(category)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        background, foreground = self._header_colors()
        item.setBackground(background)
        item.setForeground(foreground)
        item.setSizeHint(QSize(0, 26))
        item.setToolTip(f"{category} function blocks")
        item.setData(self._ITEM_KIND_ROLE, self._KIND_HEADER)
        self.addItem(item)

    def _add_block_item(self, type_name: str, category: str) -> None:
        item = QListWidgetItem(type_name)
        item.setData(Qt.ItemDataRole.UserRole, type_name)
        item.setToolTip(BLOCK_DESCRIPTIONS.get(type_name, f"{type_name} function block."))
        # Subtle theme-derived tint so blocks visually belong to their group.
        item.setBackground(self._block_tint())
        item.setData(self._ITEM_KIND_ROLE, self._KIND_BLOCK)
        self.addItem(item)

    # -- theme-aware color helpers (issue #20) ----------------------------

    def _header_colors(self) -> tuple[QColor, QColor]:
        """(background, foreground) for a category header row.

        Uses the theme accent (Highlight) with HighlightedText so the header
        bar inverts correctly with the light/dark theme switcher.
        """
        pal = app_palette()
        return pal.color(QPalette.ColorRole.Highlight), pal.color(
            QPalette.ColorRole.HighlightedText
        )

    def _block_tint(self) -> QColor:
        """Subtle per-block tint derived from the current theme accent."""
        color = app_palette().color(QPalette.ColorRole.Highlight)
        color.setAlpha(22)
        return color

    def refresh_theme(self) -> None:
        """Re-apply theme-derived colors to every palette item.

        Call this after the application palette changes (the light/dark theme
        switcher) so header bars and block tints invert correctly instead of
        staying coupled to the colors present at construction time.
        """
        pal = app_palette()
        self.setPalette(pal)  # ensure the QListWidget widget itself uses the themed palette
        self.setAutoFillBackground(True)
        background, foreground = self._header_colors()
        tint = self._block_tint()
        for index in range(self.count()):
            item = self.item(index)
            if item is None:
                continue
            kind = item.data(self._ITEM_KIND_ROLE)
            if kind == self._KIND_HEADER:
                item.setBackground(background)
                item.setForeground(foreground)
            elif kind == self._KIND_BLOCK:
                item.setBackground(tint)
        # QListWidgetItem.setBackground/setForeground can defer the visual
        # update until the next natural repaint, leaving the pane showing
        # stale colors after a theme switch. Force an immediate repaint so
        # the palette inverts in sync with the rest of the UI (issue #20).
        self.viewport().update()
        self.update()
        # Scrollbars are child widgets that may keep their construction-time
        # palette; apply the themed palette to both scrollbars so the scroll
        # bar inverts with the rest of the pane (issue #20).
        for bar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            if bar is not None:
                bar.setPalette(pal)
                bar.setAutoFillBackground(True)
                bar.update()

    def mimeTypes(self) -> list[str]:
        return [BLOCK_MIME, "text/plain"]

    def mimeData(self, items: Sequence[QListWidgetItem]) -> QMimeData:
        mime = QMimeData()
        name = ""
        for item in items:
            if isinstance(item, QListWidgetItem) and default_registry.has(item.text()):
                name = item.text()
                break
        if name:
            mime.setData(BLOCK_MIME, QByteArray(name.encode("utf-8")))
            mime.setText(name)
        return mime

    def selected_block_type(self) -> str | None:
        item = self.currentItem()
        return item.text() if item is not None else None
