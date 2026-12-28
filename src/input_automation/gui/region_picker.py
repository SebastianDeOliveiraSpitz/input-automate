"""Full-screen pickers for screen regions and pixels (issue #18).

Modal dialogs that paint one captured frame full-screen and let the user drag
a rectangle or click a pixel. Results are in **pixels of the captured frame**,
which is what the REGION and X/Y pins expect.

Headless-safe: tests pass a frame or a fake grabber. Painting uses palette
colors only so it fits the theming of issue #20.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Any

import numpy as np
from PySide6.QtCore import QEventLoop, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from input_automation.capture.factory import grab_first_frame

__all__ = ["PixelPickerDialog", "RegionPickerDialog", "grab_behind"]

HIDE_DELAY_MS = 400  # the desktop fades windows out


def _grab_screen() -> np.ndarray:
    return grab_first_frame().image


def grab_behind(window: QWidget, grabber: Callable[[], np.ndarray] = _grab_screen) -> np.ndarray:
    """Capture the screen without ``window``, which would cover what to pick."""
    if not window.isVisible():
        return grabber()
    window.hide()
    try:
        loop = QEventLoop()
        QTimer.singleShot(HIDE_DELAY_MS, loop.quit)
        loop.exec()
        return grabber()
    finally:
        window.show()


def _frame_to_qimage(frame: np.ndarray) -> QImage:
    """Convert a BGR numpy frame to an RGB QImage that owns its pixel data."""
    height, width, _channels = frame.shape
    image = QImage(frame.data, width, height, 3 * width, QImage.Format.Format_RGB888)
    # rgbSwapped() deep-copies with R<->B swapped, so the numpy buffer can be
    # released once this returns.
    return image.rgbSwapped()


class _FramePicker(QDialog):
    """Shows a frame as large as possible, with a hint and OK/Cancel on top of it."""

    def __init__(
        self,
        title: str,
        hint: str,
        frame: np.ndarray | None,
        parent: QWidget | None,
        grabber: Callable[[], np.ndarray] | None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowState(Qt.WindowState.WindowFullScreen)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

        self._frame: np.ndarray | None = None
        try:
            if frame is None:
                frame = (grabber or _grab_screen)()
            self._frame = np.ascontiguousarray(frame)
        except Exception as exc:  # noqa: BLE001 - no display / no backend
            hint = f"The screen could not be captured: {exc}"
        self._pixmap = QPixmap()
        if self._frame is not None:
            self._pixmap = QPixmap.fromImage(_frame_to_qimage(self._frame))

        self._bar = QWidget(self)
        self._bar.setAutoFillBackground(True)
        self._bar.setCursor(Qt.CursorShape.ArrowCursor)
        self._hint = QLabel(hint)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        assert isinstance(ok_button, QPushButton)
        self._ok_button = ok_button
        self._ok_button.setEnabled(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QHBoxLayout(self._bar)
        layout.addWidget(self._hint)
        layout.addWidget(buttons)
        self._place_bar(0)

    def _has_result(self) -> bool:
        raise NotImplementedError

    def _result_changed(self) -> None:
        self._ok_button.setEnabled(self._has_result())
        self.update()

    # -- geometry ---------------------------------------------------------

    def _place_bar(self, mouse_y: float) -> None:
        """Keep the bar in the half of the screen where the mouse is not."""
        size = self._bar.sizeHint()
        self._bar.resize(size)
        at_bottom = mouse_y < self.height() / 2
        self._bar.move(
            max(0, (self.width() - size.width()) // 2),
            self.height() - size.height() - 24 if at_bottom else 24,
        )

    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._place_bar(0)

    def _display_rect(self) -> QRectF:
        """Rect (widget coords) where the pixmap is painted, centered."""
        if self._pixmap.isNull() or self.width() <= 0 or self.height() <= 0:
            return QRectF()
        pw, ph = self._pixmap.width(), self._pixmap.height()
        scale = min(self.width() / pw, self.height() / ph)
        dw, dh = pw * scale, ph * scale
        return QRectF((self.width() - dw) / 2, (self.height() - dh) / 2, dw, dh)

    def _scale(self) -> float:
        return self._display_rect().width() / max(self._pixmap.width(), 1)

    def _to_image(self, point: QPoint) -> QPointF:
        """Widget coords -> image coords, moved onto the image if beside it."""
        area, scale = self._display_rect(), self._scale()
        return QPointF(
            min(max((point.x() - area.x()) / scale, 0.0), float(self._pixmap.width())),
            min(max((point.y() - area.y()) / scale, 0.0), float(self._pixmap.height())),
        )

    # -- input ------------------------------------------------------------

    def mouseMoveEvent(self, event: Any) -> None:
        self._place_bar(event.position().y())

    def keyPressEvent(self, event: Any) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.accept()
        else:
            super().keyPressEvent(event)  # Esc rejects

    def accept(self) -> None:
        if self._has_result():
            super().accept()

    # -- paint ------------------------------------------------------------

    def paintEvent(self, event: Any) -> None:
        del event
        painter = QPainter(self)
        painter.fillRect(self.rect(), self.palette().color(QPalette.ColorRole.Window))
        if not self._pixmap.isNull():
            painter.drawPixmap(self._display_rect().toRect(), self._pixmap)
            painter.setPen(QPen(self.palette().color(QPalette.ColorRole.Highlight), 2))
            self._paint_result(painter)
        painter.end()

    def _paint_result(self, painter: QPainter) -> None:
        raise NotImplementedError


class RegionPickerDialog(_FramePicker):
    """Drag a rectangle over a full-screen frame; confirm returns image pixels."""

    def __init__(
        self,
        frame: np.ndarray | None = None,
        parent: QWidget | None = None,
        *,
        grabber: Callable[[], np.ndarray] | None = None,
    ) -> None:
        self._origin: QPoint | None = None  # drag start (widget coords)
        self._current: QPoint | None = None  # drag current (widget coords)
        self._selection: QRect | None = None  # image pixels
        super().__init__(
            "Select region",
            "Drag a rectangle to pick a region, then press OK. Esc cancels.",
            frame,
            parent,
            grabber,
        )

    def region(self) -> QRect | None:
        """Selection in pixels of the captured frame, or None."""
        return self._selection

    def _has_result(self) -> bool:
        return self._selection is not None

    def _selected_pixels(self, start: QPoint, end: QPoint) -> QRect | None:
        """All pixels touched by a drag; None for a mere click or outside the frame."""
        if self._pixmap.isNull():
            return None
        a, b = self._to_image(start), self._to_image(end)
        left, right = sorted((a.x(), b.x()))
        top, bottom = sorted((a.y(), b.y()))
        if right <= left or bottom <= top:
            return None
        # Rounding errors must not add a pixel, hence the small tolerance.
        x, y = math.floor(left + 1e-6), math.floor(top + 1e-6)
        return QRect(x, y, math.ceil(right - 1e-6) - x, math.ceil(bottom - 1e-6) - y)

    def mousePressEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = self._current = event.position().toPoint()
            self._selection = None
            self._result_changed()

    def mouseMoveEvent(self, event: Any) -> None:
        super().mouseMoveEvent(event)
        if self._origin is not None:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: Any) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._selection = self._selected_pixels(self._origin, event.position().toPoint())
            self._origin = self._current = None
            self._result_changed()

    def _paint_result(self, painter: QPainter) -> None:
        fill = QColor(self.palette().color(QPalette.ColorRole.Highlight))
        fill.setAlpha(60)
        painter.setBrush(fill)
        if self._origin is not None and self._current is not None:
            painter.drawRect(QRect(self._origin, self._current).normalized())
        elif self._selection is not None:
            area, scale, rect = self._display_rect(), self._scale(), self._selection
            painter.drawRect(
                QRectF(
                    area.x() + rect.x() * scale,
                    area.y() + rect.y() * scale,
                    rect.width() * scale,
                    rect.height() * scale,
                )
            )


class PixelPickerDialog(_FramePicker):
    """Click a pixel on a full-screen frame; report its position and BGR color."""

    def __init__(
        self,
        frame: np.ndarray | None = None,
        parent: QWidget | None = None,
        *,
        grabber: Callable[[], np.ndarray] | None = None,
    ) -> None:
        self._pixel: QPoint | None = None  # image pixels
        super().__init__(
            "Pick pixel",
            "Click a pixel to sample its color, then press OK. Esc cancels.",
            frame,
            parent,
            grabber,
        )

    def pixel(self) -> tuple[int, int, int, int, int] | None:
        """``(x, y, b, g, r)`` of the clicked pixel, or None."""
        if self._pixel is None or self._frame is None:
            return None
        x, y = self._pixel.x(), self._pixel.y()
        b, g, r = (int(v) for v in self._frame[y, x])
        return x, y, b, g, r

    def _has_result(self) -> bool:
        return self._pixel is not None

    def mousePressEvent(self, event: Any) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._pixmap.isNull():
            return
        point = self._to_image(event.position().toPoint())
        self._pixel = QPoint(
            min(int(point.x()), self._pixmap.width() - 1),
            min(int(point.y()), self._pixmap.height() - 1),
        )
        picked = self.pixel()
        assert picked is not None
        x, y, b, g, r = picked
        self._hint.setText(f"x={x}, y={y}  BGR=({b}, {g}, {r})")
        self._place_bar(event.position().y())
        self._result_changed()

    def _paint_result(self, painter: QPainter) -> None:
        if self._pixel is None:
            return
        area, scale = self._display_rect(), self._scale()
        cx = area.x() + (self._pixel.x() + 0.5) * scale
        cy = area.y() + (self._pixel.y() + 0.5) * scale
        painter.drawLine(QPointF(cx - 12, cy), QPointF(cx + 12, cy))
        painter.drawLine(QPointF(cx, cy - 12), QPointF(cx, cy + 12))
        painter.drawRect(QRectF(cx - 6, cy - 6, 12, 12))
