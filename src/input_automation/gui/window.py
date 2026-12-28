"""The main window: palette, canvas and properties; open/save and run/stop."""

from __future__ import annotations

import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSettings,
    QStandardPaths,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QCloseEvent,
    QColor,
    QGuiApplication,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QFormLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QToolButton,
    QWidget,
)

from input_automation import __version__
from input_automation.engine.scan import ScanExecutor
from input_automation.engine.wires import (
    WireGraph,
    WireGraphError,
)
from input_automation.gui import icons
from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.documents import (
    RecentProjects,
    canvas_to_project,
    copy_blocks,
    paste_blocks,
    project_name,
    project_to_canvas,
)
from input_automation.gui.history import History
from input_automation.gui.palette import BlockPalette, PaletteSidebar
from input_automation.gui.properties import PropertiesPanel
from input_automation.gui.theme import (
    DARK,
    LIGHT,
    SYSTEM,
    THEME_SETTING_KEY,
    apply_theme,
    colors,
    desktop_setting,
)
from input_automation.gui.widgets import (
    ICON_SIZE,
    HeaderBar,
    Toast,
    flat_button,
    refresh_icons,
    rounded_menu,
)
from input_automation.io.bundle import IOBundle
from input_automation.io.capture import CaptureInputProvider
from input_automation.io.evdev import EvdevInputProvider
from input_automation.io.uinput import UinputOutputProvider
from input_automation.project import (
    load_project,
    save_project,
)

RUN_CYCLE_MS = 50  # scan cycle period while the canvas is running (20 Hz)

GUI_CONFIG_DIR = Path.home() / ".config" / "input-automate"
SETTINGS_FILE = GUI_CONFIG_DIR / "gui.ini"
APPLICATIONS = QStandardPaths.StandardLocation.ApplicationsLocation
LAYOUT_VERSION = 2  # of the saved sidebar layout; others are ignored
RESIZE_MARGIN = 5  # width of the window edges that resize it
RUN_TOOLTIP = "Start or stop the automation (F5)"
PROJECT_FILE_FILTER = "Project files (*.yaml *.yml *.json)"


class CanvasWindow(QMainWindow):
    """Top-level window: palette dock + canvas, project save/open, validate, run/stop."""

    def __init__(
        self, parent: QWidget | None = None, *, settings: QSettings | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("input-automation — function block canvas")
        self._executor: ScanExecutor | None = None
        self._timer: QTimer | None = None
        self._io: IOBundle | None = None
        self._cycle_count = 0
        self._path: Path | None = None
        self._dirty = False
        GUI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self._settings = settings or QSettings(
            str(SETTINGS_FILE), QSettings.Format.IniFormat
        )
        app = QApplication.instance()
        self._theme = (
            apply_theme(cast(QApplication, app), self._settings)
            if app is not None
            else "light"
        )
        self._canvas = BlockCanvas()  # after the theme, which colours its icons
        self._history = History(self._canvas)
        self._saved_state = self._canvas.state()
        self._recent = RecentProjects(self._settings)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)  # the header bar replaces it
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)  # round corners
        self._edges = Qt.Edge(0)
        self.setCentralWidget(self._canvas)

        self._palette = BlockPalette()
        self._palette.blockChosen.connect(self._canvas.add_block_in_view)
        self._canvas.set_palette(self._palette)
        self._sidebar = PaletteSidebar(self._palette)
        self._palette_dock = self._add_sidebar(
            "palette_dock", self._sidebar, Qt.DockWidgetArea.LeftDockWidgetArea, 230
        )

        self._properties = PropertiesPanel()
        self._canvas.selectionChanged.connect(self._show_selection)
        self._properties.parametersChanged.connect(self._canvas.parameters_changed)
        self._properties.renameRequested.connect(self._rename_block)
        self._properties.deleteRequested.connect(self._canvas.delete_selected)
        self._properties_dock = self._add_sidebar(
            "properties_dock", self._properties, Qt.DockWidgetArea.RightDockWidgetArea, 290
        )
        self._toast = Toast(self)
        self._build_actions()
        self._build_header()
        # Remember the panel's last size, position and visibility so it stops
        # dominating the canvas on every start (issue #14).
        self.resize(1200, 760)
        geometry = self._settings.value("main/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        window_state = self._settings.value("main/windowState")
        if window_state is not None:
            self.restoreState(window_state, LAYOUT_VERSION)
        self._canvas.graphChanged.connect(self._mark_dirty)
        self._canvas.layoutChanged.connect(self._mark_dirty)
        self._canvas.wiringRefused.connect(self._report)
        self._canvas.graphChanged.connect(self._on_graph_edited)
        self._update_title()
        self.statusBar().setSizeGripEnabled(False)
        QGuiApplication.styleHints().colorSchemeChanged.connect(self._desktop_scheme_changed)

    def _add_sidebar(
        self, name: str, content: QWidget, area: Qt.DockWidgetArea, width: int
    ) -> QDockWidget:
        """A resizable sidebar without a title bar; the header bar toggles it."""
        dock = QDockWidget(self)
        dock.setObjectName(name)
        dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        dock.setTitleBarWidget(QWidget())
        content.setMinimumWidth(200)
        dock.setWidget(content)
        self.addDockWidget(area, dock)
        self.resizeDocks([dock], [width], Qt.Orientation.Horizontal)
        return dock

    def _show_selection(self) -> None:
        self._properties.set_block(self._canvas.selected_block())

    def _rename_block(self, block_id: str, name: str) -> None:
        try:
            self._canvas.rename_block(block_id, name)
        except WireGraphError as exc:
            self._report(str(exc))

    def _report(self, message: str) -> None:
        self._toast.show_message(message)

    def _checked_graph(self) -> WireGraph | None:
        """The diagram as a graph that can run; ``None`` after reporting why not."""
        try:
            graph = self._canvas.to_graph()
            graph.topological_order()  # refuses cyclic graphs
        except Exception as exc:  # noqa: BLE001 - report in the status bar
            self._report(f"this cannot run: {exc}")
            return None
        return graph

    def _validate(self) -> None:
        graph = self._checked_graph()
        if graph is not None:
            self._report(
                f"no problems found: {len(graph.blocks())} blocks, {len(graph.wires())} wires"
            )

    # -- run / stop -------------------------------------------------------

    def _toggle_run(self, _checked: bool = False) -> None:
        del _checked  # state is driven by _timer/_executor, not the action
        if self._timer is not None:
            self._stop_run()
            return
        graph = self._checked_graph()
        if graph is None:
            self._run_action.setChecked(False)
            return
        self._properties.stop_recording()
        self._io = IOBundle(
            [EvdevInputProvider(), CaptureInputProvider()], [UinputOutputProvider()]
        )
        self._executor = ScanExecutor(
            graph,
            cycle_time_s=RUN_CYCLE_MS / 1000,
            read_inputs=self._io.read,
            write_outputs=self._io.write,
        )
        self._cycle_count = 0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(RUN_CYCLE_MS)
        self._timer.timeout.connect(self._run_cycle)
        self._run_action.setChecked(True)
        self._show_run_state("Stop", RUN_TOOLTIP)
        self._canvas.set_live(True)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._io.open(graph)  # new virtual devices take a moment
        finally:
            QApplication.restoreOverrideCursor()
        self._timer.start()
        self._run_cycle()  # first cycle right away

    def _run_cycle(self) -> None:
        assert self._executor is not None and self._io is not None
        try:
            self._executor.run_once()
        except Exception as exc:  # noqa: BLE001 - stop cleanly, report in bar
            self._stop_run()
            self._report(f"stopped because of an error: {exc}")
            return
        self._cycle_count += 1
        self._canvas.refresh_pin_values(self._executor.graph)
        problems = self._io.problems
        self.statusBar().showMessage(
            f"Running with problems: {'; '.join(problems)}"
            if problems
            else f"Running · {self._cycle_count} cycles"
        )

    def _stop_run(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer.deleteLater()
            self._timer = None
        if self._io is not None:
            self._io.close()
            self._io = None
        self._executor = None
        self._run_action.setChecked(False)
        self._show_run_state("Run", RUN_TOOLTIP)
        self._canvas.set_live(False)
        self.statusBar().showMessage("Stopped")

    def _show_run_state(self, text: str, tooltip: str) -> None:
        self._run_action.setText(text)
        self._run_action.setToolTip(tooltip)
        self._run_action.setIcon(
            icons.icon("stop" if text == "Stop" else "run", QColor(Qt.GlobalColor.white))
        )

    # -- edit-while-running guard ----------------------------------------

    def _on_graph_edited(self) -> None:
        """Auto-stop the engine when the graph is edited while running (issue #15).

        Edits made while the scan engine runs are silently ignored: the
        executor keeps cycling the configuration captured at start time, so
        the GUI would keep showing stale pin values and block states.
        Stopping the engine forces the user to click Apply/Run again so the
        new configuration is loaded fresh, and a clear pending-edits
        indication is shown.
        """
        if self._timer is None:
            return
        self._stop_run()
        self._show_run_state(
            "Apply",
            "The graph was edited while running. Click Apply to restart the "
            "engine with the current configuration.",
        )
        self.statusBar().showMessage(
            "Engine stopped: graph edited while running — click Apply to "
            "restart with the new configuration.",
            0,
        )

    # -- actions and header bar -------------------------------------------

    def _action(
        self,
        text: str,
        tooltip: str,
        slot: Callable[[], object],
        shortcut: QKeySequence | QKeySequence.StandardKey | str | None = None,
    ) -> QAction:
        """An action whose shortcut works although there is no menu bar."""
        action = QAction(text, self)
        if shortcut is not None:
            action.setShortcut(QKeySequence(shortcut))
            keys = action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)
            tooltip = f"{tooltip} ({keys})"
        action.setToolTip(tooltip)
        action.triggered.connect(lambda: slot())
        self.addAction(action)
        return action

    def _toggle(self, text: str, tooltip: str, dock: QDockWidget, shortcut: str) -> QAction:
        """A checkable action that shows or hides a sidebar."""
        action = QAction(text, self, checkable=True)
        action.setShortcut(QKeySequence(shortcut))
        action.setToolTip(f"{tooltip} ({shortcut})")
        action.setChecked(not dock.isHidden())
        action.toggled.connect(dock.setVisible)
        dock.visibilityChanged.connect(lambda _visible: action.setChecked(not dock.isHidden()))
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        keys = QKeySequence.StandardKey
        self._new_act = self._action(
            "New", "Create a new empty project", self._new, keys.New
        )
        self._open_act = self._action("Open…", "Open a project file", self._open, keys.Open)
        self._open_act.setIconText("Open")
        self._save_act = self._action("Save", "Save the project", self._save, keys.Save)
        self._save_as_act = self._action(
            "Save As…", "Save the project under a new name", self._save_as, "Ctrl+Shift+S"
        )
        self._check_act = self._action(
            "Check for Problems", "Check blocks and wires without running", self._validate, "F7"
        )
        self._shortcuts_act = self._action(
            "Keyboard Shortcuts", "Show all shortcuts", self._show_shortcuts, "Ctrl+?"
        )
        self._quit_act = self._action("Quit", "Close the application", self.close, keys.Quit)
        self._undo_act = self._action("Undo", "Undo", lambda: self._travel(back=True), keys.Undo)
        self._redo_act = self._action(
            "Redo", "Redo", lambda: self._travel(back=False), "Ctrl+Shift+Z"
        )
        self._redo_act.setShortcuts([QKeySequence("Ctrl+Shift+Z"), QKeySequence("Ctrl+Y")])
        self._history.changed.connect(self._show_history)
        self._cut_act = self._action("Cut", "Cut blocks", self._cut, keys.Cut)
        self._copy_act = self._action("Copy", "Copy blocks", self._copy, keys.Copy)
        self._paste_act = self._action("Paste", "Paste blocks", self._paste, keys.Paste)
        self._duplicate_act = self._action(
            "Duplicate", "Duplicate blocks", self._duplicate, "Ctrl+D"
        )
        self._all_act = self._action("Select All", "Select all blocks", self._select_all, "Ctrl+A")
        self._canvas.menuRequested.connect(self._show_canvas_menu)
        self._run_action = QAction("Run", self, checkable=True)
        self._run_action.setShortcut(QKeySequence("F5"))
        self._run_action.triggered.connect(self._toggle_run)
        self.addAction(self._run_action)
        self._show_run_state("Run", RUN_TOOLTIP)
        self._view_palette_act = self._toggle(
            "Blocks", "Show or hide the blocks", self._palette_dock, "F9"
        )
        self._view_properties_act = self._toggle(
            "Properties", "Show or hide the properties", self._properties_dock, "Shift+F9"
        )
        canvas = self._canvas
        self._action("Zoom in", "Zoom in", lambda: canvas.zoom(1.25), "Ctrl++")
        self._action("Zoom in", "Zoom in", lambda: canvas.zoom(1.25), "Ctrl+=")
        self._action("Zoom out", "Zoom out", lambda: canvas.zoom(0.8), "Ctrl+-")
        self._action("Original size", "Original size", canvas.original_size, "Ctrl+0")
        self._action("Show everything", "Show the whole diagram", canvas.show_all, "Ctrl+9")
        self._action("Search blocks", "Search blocks", self._search_blocks, "Ctrl+F")

    def _build_header(self) -> None:
        """Arrange the actions the way GNOME applications do."""
        layout = desktop_setting("org.gnome.desktop.wm.preferences", "button-layout")
        self._header = HeaderBar(
            self, minimize="minimize" in layout, maximize="maximize" in layout
        )
        self._recent_menu = rounded_menu(QMenu(self))
        self._recent_menu.aboutToShow.connect(self._refresh_recent_menu)
        self._refresh_recent_menu()

        open_button = QToolButton()
        open_button.setProperty("kind", "split")
        open_button.setDefaultAction(self._open_act)
        open_button.setMenu(self._recent_menu)
        open_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        new_button = flat_button("new", self._new_act.toolTip())
        new_button.clicked.connect(lambda: self._new())
        self._undo_button = flat_button("undo", self._undo_act.toolTip())
        self._undo_button.clicked.connect(self._undo_act.trigger)
        self._redo_button = flat_button("redo", self._redo_act.toolTip())
        self._redo_button.clicked.connect(self._redo_act.trigger)
        save_button = QToolButton()
        save_button.setProperty("kind", "flat")
        save_button.setDefaultAction(self._save_act)
        run_button = QToolButton()
        run_button.setProperty("kind", "run")
        run_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        run_button.setIconSize(ICON_SIZE)
        run_button.setDefaultAction(self._run_action)
        menu_button = flat_button("menu", "Main menu")
        menu_button.setMenu(self._main_menu())
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._header.set_content(
            [
                self._sidebar_button("sidebar-left", self._view_palette_act),
                open_button,
                new_button,
                self._undo_button,
                self._redo_button,
            ],
            [
                run_button,
                save_button,
                menu_button,
                self._sidebar_button("sidebar-right", self._view_properties_act),
            ],
        )
        self.setMenuWidget(self._header)
        self._show_history()

    @staticmethod
    def _sidebar_button(icon_name: str, action: QAction) -> QToolButton:
        button = flat_button(icon_name, action.toolTip())
        button.setCheckable(True)
        button.setChecked(action.isChecked())
        button.toggled.connect(action.setChecked)
        action.toggled.connect(button.setChecked)
        return button

    def _main_menu(self) -> QMenu:
        menu = rounded_menu(QMenu(self))
        menu.addActions([self._save_as_act, self._check_act])
        menu.addSeparator()
        look = rounded_menu(menu.addMenu("Appearance"))
        group = QActionGroup(self)
        chosen = str(self._settings.value(THEME_SETTING_KEY, SYSTEM))
        for text, scheme in (("Follow System", SYSTEM), ("Light", LIGHT), ("Dark", DARK)):
            action = QAction(text, self, checkable=True)
            action.setChecked(scheme == chosen)
            action.triggered.connect(partial(self._choose_scheme, scheme))
            group.addAction(action)
            look.addAction(action)
        menu.addSeparator()
        menu.addActions([self._shortcuts_act])
        menu.addAction(self._action("About Input Automation", "Version", self._show_about))
        menu.addSeparator()
        menu.addAction(self._quit_act)
        return menu

    # -- editing ----------------------------------------------------------

    def _travel(self, *, back: bool) -> None:
        """Undo or redo one step."""
        if back:
            self._history.undo()
        else:
            self._history.redo()
        self._dirty = self._canvas.state() != self._saved_state
        self._update_title()

    def _show_history(self) -> None:
        self._undo_button.setEnabled(self._history.can_undo())
        self._redo_button.setEnabled(self._history.can_redo())

    def _document_is_saved(self) -> None:
        """The diagram is what is in the file, or a new one."""
        self._saved_state = self._canvas.state()
        self._dirty = False

    def _copy(self) -> bool:
        block_ids = self._canvas.selected_block_ids()
        if not block_ids:
            self._report("select one or more blocks first")
            return False
        QGuiApplication.clipboard().setText(copy_blocks(self._canvas, block_ids))
        return True

    def _cut(self) -> None:
        if self._copy():
            self._canvas.delete_selected()

    def _paste(self) -> None:
        try:
            paste_blocks(self._canvas, QGuiApplication.clipboard().text())
        except ValueError:  # also what the schema and the engine raise
            self._report("there are no blocks in the clipboard")

    def _duplicate(self) -> None:
        block_ids = self._canvas.selected_block_ids()
        if block_ids:
            paste_blocks(self._canvas, copy_blocks(self._canvas, block_ids))
        else:
            self._report("select one or more blocks first")

    def _select_all(self) -> None:
        self._canvas.select_blocks(self._canvas.block_ids())

    def _show_canvas_menu(self, position: QPoint) -> None:
        menu = rounded_menu(QMenu(self))
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        if self._canvas.selected_block_ids():
            menu.addActions([self._cut_act, self._copy_act])
        menu.addActions([self._paste_act])
        if self._canvas.selected_block_ids():
            menu.addActions([self._duplicate_act])
        menu.addSeparator()
        if self._canvas.has_selection():
            delete = menu.addAction("Delete")
            delete.triggered.connect(lambda: self._canvas.delete_selected())
        menu.addActions([self._all_act])
        menu.popup(position)

    def _search_blocks(self) -> None:
        self._view_palette_act.setChecked(True)
        self._sidebar.search.setFocus()
        self._sidebar.search.selectAll()

    def _show_shortcuts(self) -> None:
        """List the shortcuts of all actions, and what the mouse does."""
        rows = {
            action.text().rstrip("…"): action.shortcut().toString(
                QKeySequence.SequenceFormat.NativeText
            )
            for action in reversed(self.actions())
            if not action.shortcut().isEmpty()
        }
        rows = dict(reversed(rows.items()))
        rows |= {
            "Delete selection": "Del",
            "Cancel wiring": "Esc",
            "Move the view": "Scroll, or drag with the middle button",
            "Zoom": "Ctrl + scroll",
        }
        dialog = QDialog(self)
        dialog.setWindowTitle("Keyboard Shortcuts")
        form = QFormLayout(dialog)
        form.setContentsMargins(24, 20, 24, 24)
        form.setHorizontalSpacing(32)
        for text, shortcut in rows.items():
            label = QLabel(shortcut)
            label.setProperty("kind", "dim")
            form.addRow(text, label)
        dialog.exec()

    def _show_about(self) -> None:
        QMessageBox.about(
            self,
            "About Input Automation",
            f"<h3>Input Automation {__version__}</h3>"
            "<p>Automate inputs with function block diagrams.</p>",
        )

    # -- appearance -------------------------------------------------------

    def _choose_scheme(self, scheme: str, _checked: bool = False) -> None:
        """Persist the light/dark choice and apply it."""
        self._settings.setValue(THEME_SETTING_KEY, scheme)
        self._refresh_theme()

    def _desktop_scheme_changed(self) -> None:
        if str(self._settings.value(THEME_SETTING_KEY, SYSTEM)) == SYSTEM:
            self._refresh_theme()

    def _refresh_theme(self) -> None:
        app = QApplication.instance()
        if not isinstance(app, QApplication):
            return
        theme = apply_theme(app, self._settings)
        if theme == self._theme:
            return
        self._theme = theme
        refresh_icons(self)
        self._sidebar.refresh_theme()
        self._properties.refresh_theme()
        self._canvas.refresh_theme()
        self.update()

    # -- window without a system title bar --------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        """The window background: rounded, unless it fills the screen."""
        del event
        c = colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(c.window)
        if self.isMaximized() or self.isFullScreen():
            painter.fillRect(self.rect(), c.window)
        else:
            painter.setPen(QPen(c.border, 1))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 14, 14)
        painter.end()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self.windowHandle().installEventFilter(self)

    def _edges_at(self, position: QPointF) -> Qt.Edge:
        """The window edges at ``position`` that a drag would resize."""
        edges = Qt.Edge(0)
        if self.isMaximized() or self.isFullScreen():
            return edges
        for near, edge in (
            (position.x() < RESIZE_MARGIN, Qt.Edge.LeftEdge),
            (position.x() >= self.width() - RESIZE_MARGIN, Qt.Edge.RightEdge),
            (position.y() < RESIZE_MARGIN, Qt.Edge.TopEdge),
            (position.y() >= self.height() - RESIZE_MARGIN, Qt.Edge.BottomEdge),
        ):
            if near:
                edges |= edge
        return edges

    def _show_edges(self, edges: Qt.Edge) -> None:
        """Show the resize cursor at the edges, whatever widget is there."""
        if edges == self._edges:
            return
        if self._edges:
            QApplication.restoreOverrideCursor()
        self._edges = edges
        if edges:
            horizontal = edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge)
            vertical = edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge)
            shape = Qt.CursorShape.SizeHorCursor if horizontal else Qt.CursorShape.SizeVerCursor
            if horizontal and vertical:
                falling = edges in (
                    Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
                    Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
                )
                shape = (
                    Qt.CursorShape.SizeFDiagCursor if falling else Qt.CursorShape.SizeBDiagCursor
                )
            QApplication.setOverrideCursor(shape)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Resize the window when its edges are dragged."""
        kind = event.type()
        if watched is not self.windowHandle():
            return super().eventFilter(watched, event)
        if kind == QEvent.Type.Leave:
            self._show_edges(Qt.Edge(0))
        elif isinstance(event, QMouseEvent) and kind in (
            QEvent.Type.MouseMove,
            QEvent.Type.MouseButtonPress,
        ):
            pressed = event.buttons() != Qt.MouseButton.NoButton
            if kind == QEvent.Type.MouseMove and pressed:
                return False  # a drag that began elsewhere
            edges = self._edges_at(event.position())
            self._show_edges(edges)
            if edges and event.button() == Qt.MouseButton.LeftButton:
                self._show_edges(Qt.Edge(0))
                self.windowHandle().startSystemResize(edges)
                return True
        return False

    # -- project files ----------------------------------------------------

    def _refresh_recent_menu(self) -> None:
        self._recent_menu.clear()
        for path in self._recent.paths():
            if not Path(path).exists():
                continue
            action = QAction(_short_path(path), self._recent_menu)
            action.setData(path)
            action.triggered.connect(partial(self._open_recent, Path(path)))
            self._recent_menu.addAction(action)
        if not self._recent_menu.actions():
            empty = QAction("No recent projects", self._recent_menu)
            empty.setEnabled(False)
            self._recent_menu.addAction(empty)

    def _start_dir(self) -> Path:
        if self._path is not None and self._path.parent.exists():
            return self._path.parent
        projects_dir = GUI_CONFIG_DIR / "projects"
        projects_dir.mkdir(parents=True, exist_ok=True)
        return projects_dir

    def _ask_unsaved(self) -> QMessageBox.StandardButton:
        return QMessageBox.question(
            self,
            "Unsaved changes",
            "Save the changes to this project first?",
            QMessageBox.StandardButton.Save
            | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save,
        )

    def _may_discard(self) -> bool:
        """Whether the current diagram may go away: saved, or not wanted."""
        if not self._dirty:
            return True
        answer = self._ask_unsaved()
        if answer == QMessageBox.StandardButton.Save:
            return self._save()
        return answer == QMessageBox.StandardButton.Discard

    def _open(self) -> None:
        if not self._may_discard():
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "Open project", str(self._start_dir()), PROJECT_FILE_FILTER
        )
        if path:
            self._open_path(Path(path))

    def _open_recent(self, path: Path, _checked: bool = False) -> None:
        if self._may_discard():
            self._open_path(path)

    def _open_path(self, path: Path) -> None:
        if self._timer is not None:
            self._stop_run()
        try:
            project = load_project(path)
            project_to_canvas(project, self._canvas)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Open project", f"failed to load {path}:\n{exc}")
            return
        self._path = path
        self._document_is_saved()
        self._history.reset()
        self._recent.add(path)
        self._update_title()
        self.statusBar().showMessage(
            f"Opened {path.name}: {len(project.blocks)} blocks, {len(project.wires)} wires",
            3000,
        )

    def _save(self) -> bool:
        if self._path is None:
            return self._save_as()
        return self._save_to(self._path)

    def _save_to(self, path: Path) -> bool:
        try:
            save_project(canvas_to_project(self._canvas, project_name(path.stem)), path)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Save project", f"failed to save {path}:\n{exc}")
            return False
        self._path = path
        self._document_is_saved()
        self._recent.add(path)
        self._update_title()
        self.statusBar().showMessage(f"Saved {path}", 3000)
        return True

    def _save_as(self) -> bool:
        path_str, _selected = QFileDialog.getSaveFileName(
            self, "Save project", str(self._start_dir()), PROJECT_FILE_FILTER
        )
        if not path_str:
            return False
        path = Path(path_str)
        if path.suffix.lower() not in (".yaml", ".yml", ".json"):
            path = path.with_name(path.name + ".yaml")
            # The file dialog only asked about the name without the suffix.
            if path.exists() and not self._ask_overwrite(path):
                return False
        return self._save_to(path)

    def _ask_overwrite(self, path: Path) -> bool:
        answer = QMessageBox.question(self, "Save project", f"{path} already exists. Replace it?")
        return answer == QMessageBox.StandardButton.Yes

    def _new(self) -> None:
        if not self._may_discard():
            return
        if self._timer is not None:
            self._stop_run()
        self._canvas.clear()
        self._path = None
        self._document_is_saved()
        self._history.reset()
        self._update_title()
        self.statusBar().showMessage("New project", 2000)

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_title()

    def _update_title(self) -> None:
        name = self._path.stem if self._path else "New Project"
        folder = _short_path(str(self._path.parent)) if self._path else "Not saved yet"
        self._header.set_title(name, "Unsaved changes" if self._dirty else folder)
        self.setWindowTitle(f"{name}{' •' if self._dirty else ''} – Input Automation")

    def closeEvent(self, event: QCloseEvent) -> None:
        """Ask about unsaved changes, release all devices, and persist window
        geometry and dock layout (issue #14)."""
        if not self._may_discard():
            event.ignore()
            return
        if self._timer is not None:
            self._stop_run()
        self._properties.stop_recording()
        self._settings.setValue("main/geometry", self.saveGeometry())
        self._settings.setValue("main/windowState", self.saveState(LAYOUT_VERSION))
        super().closeEvent(event)


def _short_path(path: str) -> str:
    """``path`` with the home directory as ``~``."""
    home = str(Path.home())
    return f"~{path[len(home):]}" if path.startswith(home + "/") else path


def run(path: Path | None = None) -> None:
    """Show the main window, with the project ``path`` opened if given."""
    # For the window icon and grouping. Must come first: Qt registers the name
    # with the desktop portal once, when the application is created. The portal
    # refuses names without a menu entry (installed by system-setup.sh).
    if QStandardPaths.locate(APPLICATIONS, "input-automation.desktop"):
        QGuiApplication.setDesktopFileName("input-automation")
    # Follows the desktop's light/dark setting and uses its own file dialogs.
    os.environ.setdefault("QT_QPA_PLATFORMTHEME", "xdgdesktopportal")
    app = QApplication.instance() or QApplication([])
    win = CanvasWindow()
    win.show()
    if path is not None:
        win._open_path(path)
    app.exec()
