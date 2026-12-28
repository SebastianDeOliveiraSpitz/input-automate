"""The main window: palette, canvas and properties; open/save and run/stop."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import cast

from PySide6.QtCore import (
    QSettings,
    QStandardPaths,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QGuiApplication,
    QKeySequence,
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
RUN_TOOLTIP = "Start/stop the cyclic scan engine: read inputs, evaluate blocks, write outputs (F5)"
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

        bar = self.addToolBar("canvas")
        bar.setObjectName("canvas_toolbar")
        self._new_act = QAction("New", self)
        self._new_act.setToolTip("Create a new empty project")
        self._new_act.setShortcut(QKeySequence.StandardKey.New)
        self._new_act.triggered.connect(lambda: self._new())
        self._open_act = QAction("Open…", self)
        self._open_act.setToolTip("Open a project file (.yaml or .json)")
        self._open_act.setShortcut(QKeySequence.StandardKey.Open)
        self._open_act.triggered.connect(lambda: self._open())
        self._save_act = QAction("Save", self)
        self._save_act.setToolTip("Save the current project")
        self._save_act.setShortcut(QKeySequence.StandardKey.Save)
        self._save_act.triggered.connect(lambda: self._save())
        validate_act = QAction("Validate graph", self)
        validate_act.setToolTip("Check the wiring graph: blocks, pins, pin types and cycles")
        validate_act.triggered.connect(self._validate)
        self._run_action = QAction("Run", self)
        self._run_action.setToolTip(RUN_TOOLTIP)
        self._run_action.setShortcut(QKeySequence("F5"))
        self._run_action.setCheckable(True)
        self._run_action.triggered.connect(self._toggle_run)
        bar.addAction(self._new_act)
        bar.addAction(self._open_act)
        bar.addAction(self._save_act)
        bar.addSeparator()
        bar.addAction(validate_act)
        bar.addAction(self._run_action)
        self._build_menu_bar()
        # Remember the panel's last size, position and visibility so it stops
        # dominating the canvas on every start (issue #14).
        geometry = self._settings.value("main/geometry")
        if geometry is not None:
            self.restoreGeometry(geometry)
        window_state = self._settings.value("main/windowState")
        if window_state is not None:
            self.restoreState(window_state)

        self._canvas.graphChanged.connect(self._mark_dirty)
        self._canvas.layoutChanged.connect(self._mark_dirty)
        self._canvas.wiringRefused.connect(self._report)
        self._canvas.graphChanged.connect(self._on_graph_edited)
        self._update_title()
        self.statusBar().showMessage(
            "Drag blocks from the palette. Drag from an output pin to an input pin, or click "
            "one after the other, to wire. Ctrl+wheel zooms."
        )

    def _report(self, message: str) -> None:
        self.statusBar().showMessage(message, 8000)

    def _checked_graph(self) -> WireGraph | None:
        """The diagram as a graph that can run; ``None`` after reporting why not."""
        try:
            graph = self._canvas.to_graph()
            graph.topological_order()  # refuses cyclic graphs
        except Exception as exc:  # noqa: BLE001 - report in the status bar
            self._report(f"invalid graph: {exc}")
            return None
        return graph

    def _validate(self) -> None:
        graph = self._checked_graph()
        if graph is not None:
            self._report(f"graph OK: {len(graph.blocks())} blocks, {len(graph.wires())} wires")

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
        self._run_action.setText("Stop")
        self._run_action.setToolTip(RUN_TOOLTIP)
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
            self.statusBar().showMessage(f"run error: {exc}")
            return
        self._cycle_count += 1
        self._canvas.refresh_pin_values(self._executor.graph)
        problems = self._io.problems
        self.statusBar().showMessage(
            f"running with problems: {'; '.join(problems)}"
            if problems
            else f"running: {self._cycle_count} cycles"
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
        self._run_action.setText("Run")
        self._run_action.setToolTip(RUN_TOOLTIP)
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
        save_as_act.setShortcut(QKeySequence.StandardKey.SaveAs)
        save_as_act.triggered.connect(lambda: self._save_as())
        file_menu.addAction(save_as_act)
        file_menu.addSeparator()
        self._recent_menu: QMenu = file_menu.addMenu("Open Recent")
        file_menu.addSeparator()
        exit_act = QAction("Exit", self)
        exit_act.setToolTip("Close the application")
        exit_act.setShortcut(QKeySequence.StandardKey.Quit)
        exit_act.triggered.connect(lambda: self.close())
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
            action.triggered.connect(partial(self._open_recent, Path(path)))
            self._recent_menu.addAction(action)
        if not self._recent_menu.actions():
            empty = QAction("(no recent projects)", self)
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
        return self._save_to(self._path)

    def _save_to(self, path: Path) -> bool:
        try:
            save_project(canvas_to_project(self._canvas, project_name(path.stem)), path)
        except Exception as exc:  # noqa: BLE001 - show the failure in a dialog
            QMessageBox.critical(self, "Save project", f"failed to save {path}:\n{exc}")
            return False
        self._path = path
        self._dirty = False
        self._recent.add(path)
        self._update_title()
        self.statusBar().showMessage(f"saved {path}", 3000)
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
        """Ask about unsaved changes, release all devices, and persist window
        geometry and dock layout (issue #14)."""
        if not self._may_discard():
            event.ignore()
            return
        if self._timer is not None:
            self._stop_run()
        self._properties.stop_recording()
        self._settings.setValue("main/geometry", self.saveGeometry())
        self._settings.setValue("main/windowState", self.saveState())
        super().closeEvent(event)


def run(path: Path | None = None) -> None:
    """Show the main window, with the project ``path`` opened if given."""
    # For the window icon and grouping. Must come first: Qt registers the name
    # with the desktop portal once, when the application is created. The portal
    # refuses names without a menu entry (installed by system-setup.sh).
    if QStandardPaths.locate(APPLICATIONS, "input-automation.desktop"):
        QGuiApplication.setDesktopFileName("input-automation")
    app = QApplication.instance() or QApplication([])
    win = CanvasWindow()
    win.resize(1000, 700)
    win.show()
    if path is not None:
        win._open_path(path)
    app.exec()
