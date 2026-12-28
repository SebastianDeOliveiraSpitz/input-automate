"""The main window: palette, canvas and properties; open/save and run/stop."""

from __future__ import annotations

import contextlib
from functools import partial
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QSettings,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QDockWidget,
    QFileDialog,
    QMainWindow,
    QMenu,
    QMessageBox,
    QWidget,
)

from input_automation.engine.scan import ScanExecutor
from input_automation.engine.wires import (
    WireGraph,
)
from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.documents import (
    RecentProjects,
    canvas_to_project,
    project_name,
    project_to_canvas,
)
from input_automation.gui.palette import BlockPalette
from input_automation.gui.properties import PropertiesPanel
from input_automation.gui.theme import THEME_SETTING_KEY, apply_theme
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
PROJECT_FILE_FILTER = "Project files (*.yaml *.yml *.json)"


class CanvasWindow(QMainWindow):
    """Top-level window: palette dock + canvas, project save/open, validate, run/stop."""

    def __init__(
        self, parent: QWidget | None = None, *, settings: QSettings | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("input-automation — function block canvas")
        self._canvas = BlockCanvas()
        self._executor: ScanExecutor | None = None
        self._timer: QTimer | None = None
        self._reader: EvdevInputProvider | None = None
        self._capturer: CaptureInputProvider | None = None
        self._writer: UinputOutputProvider | None = None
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
        self._recent = RecentProjects(self._settings)
        self.setCentralWidget(self._canvas)

        self._palette = BlockPalette()
        self._canvas.set_palette(self._palette)
        self._palette_dock = QDockWidget("Palette", self)
        self._palette_dock.setObjectName("palette_dock")
        self._palette_dock.setWidget(self._palette)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self._palette_dock)

        self._properties = PropertiesPanel()
        self._canvas.selectionChanged.connect(
            lambda: self._properties.set_block(self._canvas.selected_block())
        )
        self._properties.parametersChanged.connect(self._canvas.graphChanged)
        self._properties_dock = QDockWidget("Properties", self)
        self._properties_dock.setObjectName("properties_dock")
        self._properties_dock.setWidget(self._properties)
        self._properties_dock.setMinimumWidth(240)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self._properties_dock)

        # Remember the panel's last size, position and visibility so it stops
        # dominating the canvas on every start (issue #14).
        geometry = self._settings.value("main/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        window_state = self._settings.value("main/windowState")
        if window_state is not None:
            self.restoreState(window_state)

        bar = self.addToolBar("canvas")
        self._new_act = QAction("New", self)
        self._new_act.setToolTip("Create a new empty project")
        self._new_act.triggered.connect(self._new)
        self._open_act = QAction("Open…", self)
        self._open_act.setToolTip("Open a project file (.yaml or .json)")
        self._open_act.triggered.connect(self._open)
        self._save_act = QAction("Save", self)
        self._save_act.setToolTip("Save the current project")
        self._save_act.triggered.connect(self._save)
        validate_act = QAction("Validate graph", self)
        validate_act.setToolTip("Check the wiring graph: blocks, pins, pin types and cycles")
        validate_act.triggered.connect(self._validate)
        self._run_action = QAction("Run", self)
        self._run_action.setToolTip(
            "Start/stop the cyclic scan engine: read inputs, evaluate blocks, write outputs"
        )
        self._run_action.setCheckable(True)
        self._run_action.triggered.connect(self._toggle_run)
        bar.addAction(self._new_act)
        bar.addAction(self._open_act)
        bar.addAction(self._save_act)
        bar.addSeparator()
        bar.addAction(validate_act)
        bar.addAction(self._run_action)
        self._build_menu_bar()
        self._canvas.graphChanged.connect(self._mark_dirty)
        self._canvas.graphChanged.connect(self._on_graph_edited)
        self._update_title()
        self.statusBar().showMessage(
            "Drag blocks from the palette; click an output pin, then an input pin to wire."
        )

    def _validate(self) -> None:
        try:
            graph = self._canvas.to_graph()
        except Exception as exc:  # noqa: BLE001 - report in the status bar
            self.statusBar().showMessage(f"invalid graph: {exc}", 5000)
            return
        self.statusBar().showMessage(
            f"graph OK: {len(graph.blocks())} blocks, {len(graph.wires())} wires",
            5000,
        )

    # -- run / stop -------------------------------------------------------

    def _toggle_run(self, _checked: bool = False) -> None:
        del _checked  # state is driven by _timer/_executor, not the action
        if self._timer is not None:
            self._stop_run()
            return
        try:
            graph = self._canvas.to_graph()
            graph.topological_order()  # refuse to run cyclic graphs
        except Exception as exc:  # noqa: BLE001 - report in the status bar
            self.statusBar().showMessage(f"invalid graph: {exc}", 5000)
            return
        reader = EvdevInputProvider()
        capturer = CaptureInputProvider()
        writer = UinputOutputProvider()

        def read_inputs(graph: WireGraph) -> None:
            reader(graph)
            capturer(graph)

        self._executor = ScanExecutor(
            graph,
            cycle_time_s=RUN_CYCLE_MS / 1000,
            read_inputs=read_inputs,
            write_outputs=writer,
        )
        self._reader, self._capturer, self._writer = reader, capturer, writer
        self._cycle_count = 0
        timer = QTimer(self)
        timer.setInterval(RUN_CYCLE_MS)
        timer.timeout.connect(self._run_cycle)
        timer.start()
        self._timer = timer
        self._run_cycle()  # first cycle right away
        self._run_action.setChecked(True)
        self._run_action.setText("Stop")
        self.statusBar().showMessage(f"running: {self._cycle_count} cycles")

    def _run_cycle(self) -> None:
        assert self._executor is not None
        try:
            self._executor.run_once()
        except Exception as exc:  # noqa: BLE001 - stop cleanly, report in bar
            self._stop_run()
            self.statusBar().showMessage(f"run error: {exc}", 5000)
            return
        self._cycle_count += 1
        self._canvas.refresh_pin_values(self._executor.graph)
        self.statusBar().showMessage(f"running: {self._cycle_count} cycles")

    def _stop_run(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        for provider in (self._reader, self._capturer, self._writer):
            if provider is not None:
                with contextlib.suppress(Exception):
                    provider.close()
        self._reader = None
        self._capturer = None
        self._writer = None
        self._executor = None
        self._run_action.setChecked(False)
        self._run_action.setText("Run")
        self.statusBar().showMessage("stopped")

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
        self._run_action.setText("Apply")
        self._run_action.setToolTip(
            "The graph was edited while running. Click Apply to restart the "
            "engine with the current configuration."
        )
        self.statusBar().showMessage(
            "Engine stopped: graph edited while running — click Apply to "
            "restart with the new configuration.",
            0,
        )

    # -- project save / open ---------------------------------------------

    def _build_menu_bar(self) -> None:
        file_menu = self.menuBar().addMenu("&File")
        file_menu.addAction(self._new_act)
        file_menu.addAction(self._open_act)
        file_menu.addAction(self._save_act)
        save_as_act = QAction("Save As…", self)
        save_as_act.setToolTip("Save the project under a new name")
        save_as_act.triggered.connect(self._save_as)
        file_menu.addAction(save_as_act)
        file_menu.addSeparator()
        self._recent_menu: QMenu = file_menu.addMenu("Open Recent")
        file_menu.addSeparator()
        exit_act = QAction("Exit", self)
        exit_act.setToolTip("Close the application")
        exit_act.triggered.connect(self.close)
        file_menu.addAction(exit_act)
        file_menu.aboutToShow.connect(self._refresh_recent_menu)
        self._refresh_recent_menu()

        view_menu = self.menuBar().addMenu("&View")
        self._view_properties_act = QAction("Properties", self, checkable=True)
        self._view_properties_act.setToolTip("Show or hide the properties panel")
        self._view_properties_act.setChecked(self._properties_dock.isVisible())
        self._view_properties_act.toggled.connect(self._properties_dock.setVisible)
        self._properties_dock.visibilityChanged.connect(
            self._view_properties_act.setChecked
        )
        view_menu.addAction(self._view_properties_act)

        self._view_palette_act = QAction("Palette", self, checkable=True)
        self._view_palette_act.setToolTip("Show or hide the block palette")
        self._view_palette_act.setChecked(self._palette_dock.isVisible())
        self._view_palette_act.toggled.connect(self._palette_dock.setVisible)
        self._palette_dock.visibilityChanged.connect(
            self._view_palette_act.setChecked
        )
        view_menu.addAction(self._view_palette_act)

        self._view_dark_act = QAction("Dark mode", self, checkable=True)
        self._view_dark_act.setToolTip(
            "Switch the canvas between the light and dark Adwaita theme"
        )
        self._view_dark_act.setChecked(self._theme == "dark")
        self._view_dark_act.toggled.connect(self._toggle_dark_mode)
        view_menu.addAction(self._view_dark_act)

    def _toggle_dark_mode(self, checked: bool) -> None:
        """Persist the dark-mode choice and re-apply the theme live."""
        app = QApplication.instance()
        if app is None:
            return
        self._settings.setValue(
            THEME_SETTING_KEY, "dark" if checked else "light"
        )
        self._theme = apply_theme(cast(QApplication, app), self._settings)
        self._palette.refresh_theme()

    def _refresh_recent_menu(self) -> None:
        self._recent_menu.clear()
        for path in self._recent.paths():
            if not Path(path).exists():
                continue
            action = QAction(path, self)
            action.setData(path)
            action.triggered.connect(partial(self._open_path, Path(path)))
            self._recent_menu.addAction(action)
        if not self._recent_menu.actions():
            empty = QAction("(no recent projects)", self)
            empty.setEnabled(False)
            self._recent_menu.addAction(empty)

    def _start_dir(self) -> Path:
        if self._path is not None and self._path.parent.exists():
            return self._path.parent
        projects_dir = GUI_CONFIG_DIR / "projects"
        if projects_dir.exists():
            return projects_dir
        return Path.home()

    def _open(self) -> None:
        path, _selected = QFileDialog.getOpenFileName(
            self, "Open project", str(self._start_dir()), PROJECT_FILE_FILTER
        )
        if not path:
            return
        self._open_path(Path(path))

    def _open_path(self, path: Path) -> None:
        try:
            project = load_project(path)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Open project", f"failed to load {path}:\n{exc}")
            return
        try:
            project_to_canvas(project, self._canvas)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Open project", f"failed to paint {path}:\n{exc}")
            return
        self._path = path
        self._dirty = False
        self._recent.add(path)
        self._update_title()
        self.statusBar().showMessage(
            f"opened {path.name}: {len(project.blocks)} blocks, {len(project.wires)} wires",
            3000,
        )

    def _save(self) -> bool:
        if self._path is None:
            return self._save_as()
        try:
            project = canvas_to_project(self._canvas, project_name(self._path.stem))
            save_project(project, self._path)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Save project", f"failed to save {self._path}:\n{exc}")
            return False
        self._dirty = False
        self._recent.add(self._path)
        self._update_title()
        self.statusBar().showMessage(f"saved {self._path}", 3000)
        return True

    def _save_as(self) -> bool:
        path_str, _selected = QFileDialog.getSaveFileName(
            self, "Save project", str(self._start_dir()), PROJECT_FILE_FILTER
        )
        if not path_str:
            return False
        path = Path(path_str)
        if path.suffix.lower() not in (".yaml", ".yml", ".json"):
            path = path.with_suffix(".yaml")
        self._path = path
        return self._save()

    def _new(self) -> None:
        self._canvas.clear()
        self._path = None
        self._dirty = False
        self._update_title()
        self.statusBar().showMessage("new project", 2000)

    def _mark_dirty(self) -> None:
        self._dirty = True
        self._update_title()

    def _update_title(self) -> None:
        name = self._path.stem if self._path else "untitled"
        title = f"input-automation — function block canvas — {name}"
        if self._path is None:
            title += " (unsaved)"
        if self._dirty:
            title += " •"
        self.setWindowTitle(title)

    def closeEvent(self, event: QCloseEvent) -> None:
        """Persist window geometry and dock layout (issue #14) so the
        properties panel remembers its last size, position and visibility."""
        self._settings.setValue("main/geometry", self.saveGeometry())
        self._settings.setValue("main/windowState", self.saveState())
        super().closeEvent(event)


def run(path: Path | None = None) -> None:
    """Show the main window, with the project ``path`` opened if given."""
    app = QApplication.instance() or QApplication([])
    win = CanvasWindow()
    win.resize(1000, 700)
    win.show()
    if path is not None:
        win._open_path(path)
    app.exec()
