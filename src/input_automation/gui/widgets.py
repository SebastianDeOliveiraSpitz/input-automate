"""Small Adwaita-like widgets that Qt does not have."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QKeySequence, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from input_automation.gui import icons
from input_automation.gui.theme import colors

ICON_SIZE = QSize(16, 16)


def flat_button(icon_name: str, tooltip: str, kind: str = "flat") -> QToolButton:
    """A header bar button that only shows an icon."""
    button = QToolButton()
    button.setProperty("kind", kind)
    button.setProperty("iconName", icon_name)
    button.setIconSize(ICON_SIZE)
    button.setIcon(icons.icon(icon_name, colors().text))
    button.setToolTip(tooltip)
    button.setAccessibleName(tooltip)
    return button


def refresh_icons(parent: QWidget) -> None:
    """Recolour the icons of all buttons made by :func:`flat_button`."""
    for button in parent.findChildren(QToolButton):
        name = button.property("iconName")
        if name:
            button.setIcon(icons.icon(name, colors().text))


def rounded_menu(menu: QMenu) -> QMenu:
    """Let the corners of a menu be round, as the style sheet wants them."""
    menu.setWindowFlag(Qt.WindowType.FramelessWindowHint)
    menu.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    return menu


class Switch(QCheckBox):
    """An on/off switch."""

    def sizeHint(self) -> QSize:
        return QSize(46, 26)

    def hitButton(self, position: QPoint) -> bool:
        return self.rect().contains(position)

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        c = colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(1.0 if self.isEnabled() else 0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(c.accent if self.isChecked() else c.control_hover)
        painter.drawRoundedRect(QRectF(0, 0, 46, 26), 13, 13)
        painter.setBrush(Qt.GlobalColor.white)
        painter.drawEllipse(QPointF(33 if self.isChecked() else 13, 13), 10, 10)
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(c.accent_text)
            painter.drawRoundedRect(QRectF(0.5, 0.5, 45, 25), 12.5, 12.5)
        painter.end()


class FormGuard(QObject):
    """Makes the fields of a form behave as part of the window.

    Scrolling through the form does not change the values under the mouse, and
    undo works on the diagram rather than on the text of a single field.
    """

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() == QEvent.Type.Wheel
            and isinstance(watched, QWidget)
            and not watched.hasFocus()
        ):
            event.ignore()
            return True
        if (
            event.type() == QEvent.Type.ShortcutOverride
            and isinstance(event, QKeyEvent)
            and (
                event.matches(QKeySequence.StandardKey.Undo)
                or event.matches(QKeySequence.StandardKey.Redo)
            )
        ):
            event.ignore()
            return True
        return False


class Toast(QLabel):
    """A short message that floats above the bottom of its parent for a while."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._parent = parent
        self.setObjectName("toast")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def show_message(self, message: str) -> None:
        parent = self._parent
        self.setText(message[:1].upper() + message[1:])
        self.setWordWrap(False)
        width = parent.width() - 80
        if self.sizeHint().width() > width:
            self.setWordWrap(True)
            self.setFixedWidth(width)
        else:
            self.setMinimumWidth(0)
            self.setMaximumWidth(width)
        self.adjustSize()
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 104)
        self.show()
        self.raise_()
        self._timer.start(3000 + 50 * len(message))


class ZoomBar(QFrame):
    """Zoom controls that float in a corner of the canvas."""

    zoom_in = Signal()
    zoom_out = Signal()
    reset = Signal()
    fit = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("zoom")
        self.setCursor(Qt.CursorShape.ArrowCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(0)
        self._percent = QToolButton()
        self._percent.setProperty("kind", "flat")
        self._percent.setToolTip("Original size (Ctrl+0)")
        self._percent.setFixedWidth(56)
        self.set_zoom(1.0)
        for button, signal in (
            (flat_button("minus", "Zoom out (Ctrl+-)"), self.zoom_out),
            (self._percent, self.reset),
            (flat_button("plus", "Zoom in (Ctrl++)"), self.zoom_in),
            (flat_button("fit", "Show everything (Ctrl+9)"), self.fit),
        ):
            button.clicked.connect(signal)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            layout.addWidget(button)

    def set_zoom(self, zoom: float) -> None:
        self._percent.setText(f"{zoom:.0%}")


class HeaderBar(QWidget):
    """GNOME's header bar: title bar and toolbar in one.

    Dragging it moves the window and double-clicking it maximizes, as the
    window has no title bar of its own.
    """

    def __init__(self, window: QWidget, *, minimize: bool, maximize: bool) -> None:
        super().__init__(window)
        self._window = window
        self._pressed: QPointF | None = None
        self._title = QLabel()
        self._title.setProperty("kind", "heading")
        self._subtitle = QLabel()
        self._subtitle.setProperty("kind", "caption")
        middle = QVBoxLayout()
        middle.setSpacing(0)
        middle.addStretch(1)
        for label in (self._title, self._subtitle):
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            middle.addWidget(label)
        middle.addStretch(1)

        self._start, self._end = QHBoxLayout(), QHBoxLayout()
        for group in (self._start, self._end):
            group.setSpacing(6)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 10, 6)
        layout.addLayout(self._start, 1)
        layout.addLayout(middle)
        layout.addLayout(self._end, 1)
        self._end.addStretch(1)
        self._window_buttons = QHBoxLayout()
        self._window_buttons.setSpacing(10)
        self._window_buttons.setContentsMargins(8, 0, 0, 0)
        for name, tooltip, wanted, action in (
            ("minimize", "Minimize", minimize, window.showMinimized),
            ("maximize", "Maximize", maximize, self._toggle_maximized),
            ("close", "Close", True, window.close),
        ):
            if wanted:
                button = flat_button(name, tooltip, "window")
                button.setIconSize(QSize(14, 14))
                button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                button.clicked.connect(lambda _checked=False, action=action: action())
                self._window_buttons.addWidget(button)
        self.setFixedHeight(50)

    def set_content(self, start: list[QWidget], end: list[QWidget]) -> None:
        for widget in start:
            self._start.addWidget(widget)
        self._start.addStretch(1)
        for widget in end:
            self._end.addWidget(widget)
        self._end.addLayout(self._window_buttons)

    def set_title(self, title: str, subtitle: str) -> None:
        self._title.setText(title)
        self._subtitle.setText(subtitle)
        self._subtitle.setVisible(bool(subtitle))

    def _toggle_maximized(self) -> None:
        if self._window.isMaximized():
            self._window.showNormal()
        else:
            self._window.showMaximized()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = event.position()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._pressed is None:
            return
        if (event.position() - self._pressed).manhattanLength() > 6:
            self._pressed = None
            self._window.windowHandle().startSystemMove()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        del event
        self._pressed = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._pressed = None
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximized()
