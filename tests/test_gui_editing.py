"""Editing in the main window, driven by real mouse events and actions."""

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLineEdit, QMessageBox

from input_automation.gui import properties
from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.window import CanvasWindow
from input_automation.project import Project, load_project, save_project
from input_automation.project.pins import PinDirection

LEFT = Qt.MouseButton.LeftButton
OUT, IN = PinDirection.OUTPUT, PinDirection.INPUT


@pytest.fixture
def window(qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CanvasWindow:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(properties, "list_devices", lambda: [])
    settings = QSettings(str(tmp_path / "gui.ini"), QSettings.Format.IniFormat)
    window = CanvasWindow(settings=settings)
    qtbot.addWidget(window)
    window.resize(1200, 800)
    window.show()
    return window


@pytest.fixture
def canvas(window: CanvasWindow) -> BlockCanvas:
    """Three NOT blocks: a on the left, b and c on the right."""
    canvas = window._canvas
    for block_id, x, y in (("a", 0, 0), ("b", 300, 0), ("c", 300, 200)):
        canvas.add_block("NOT", block_id, QPointF(x, y))
    return canvas


def port(canvas: BlockCanvas, block_id: str, pin: str, direction: PinDirection) -> QPoint:
    return canvas.mapFromScene(canvas.block_item(block_id).port_scene_pos(pin, direction))


def drag(canvas: BlockCanvas, start: QPoint, end: QPoint) -> None:
    QTest.mousePress(canvas.viewport(), LEFT, pos=start)
    QTest.mouseMove(canvas.viewport(), (start + end) / 2)
    QTest.mouseMove(canvas.viewport(), end)
    QTest.mouseRelease(canvas.viewport(), LEFT, pos=end)


def click(canvas: BlockCanvas, pos: QPoint) -> None:
    QTest.mouseClick(canvas.viewport(), LEFT, pos=pos)


class TestWiring:
    def test_one_output_can_feed_several_inputs(self, canvas: BlockCanvas) -> None:
        for target in ("b", "c"):
            drag(canvas, port(canvas, "a", "Q", OUT), port(canvas, target, "IN", IN))
        assert canvas.wires() == [("a", "Q", "b", "IN"), ("a", "Q", "c", "IN")]

    def test_click_output_then_input(self, canvas: BlockCanvas) -> None:
        click(canvas, port(canvas, "a", "Q", OUT))
        assert canvas._rubber is not None
        click(canvas, port(canvas, "b", "IN", IN))
        assert canvas.wires() == [("a", "Q", "b", "IN")]
        assert canvas._rubber is None

    def test_click_into_the_void_cancels(self, canvas: BlockCanvas) -> None:
        click(canvas, port(canvas, "a", "Q", OUT))
        click(canvas, canvas.mapFromScene(QPointF(200, 300)))
        click(canvas, port(canvas, "b", "IN", IN))
        assert canvas.wires() == []

    def test_near_miss_still_hits_the_port(self, canvas: BlockCanvas) -> None:
        offset = QPoint(8, 0)
        start = port(canvas, "a", "Q", OUT) + offset
        drag(canvas, start, port(canvas, "b", "IN", IN) - offset)
        assert canvas.wires() == [("a", "Q", "b", "IN")]

    def test_loops_are_refused_with_a_reason(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.add_wire("a", "Q", "b", "IN")
        drag(canvas, port(canvas, "b", "Q", OUT), port(canvas, "a", "IN", IN))
        assert canvas.wires() == [("a", "Q", "b", "IN")]
        assert "loop" in window.statusBar().currentMessage()

    def test_occupied_input_is_refused_with_a_reason(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.add_wire("a", "Q", "b", "IN")
        drag(canvas, port(canvas, "c", "Q", OUT), port(canvas, "b", "IN", IN))
        assert canvas.wires() == [("a", "Q", "b", "IN")]
        assert "already wired to a.Q" in window.statusBar().currentMessage()

    def test_int_output_reaches_float_input(self, canvas: BlockCanvas) -> None:
        canvas.clear()
        canvas.add_block("CTU", "count")
        canvas.add_block("GT", "gt")
        canvas.add_wire("count", "CV", "gt", "IN1")
        assert canvas.to_graph().has_wire("count", "CV", "gt", "IN1")

    def test_only_one_wire_is_selected_and_deleted(self, canvas: BlockCanvas) -> None:
        canvas.add_wire("a", "Q", "b", "IN")
        canvas.add_wire("a", "Q", "c", "IN")
        for key in canvas.wires():
            click(canvas, canvas.mapFromScene(canvas._wires[key].line().center()))
        QTest.keyClick(canvas, Qt.Key.Key_Delete)
        assert canvas.wires() == [("a", "Q", "b", "IN")]

    def test_block_on_top_of_a_wire_can_be_selected(self, canvas: BlockCanvas) -> None:
        wire = canvas.add_wire("a", "Q", "c", "IN")
        canvas.add_block("AND", "top", wire.line().center() - QPointF(80, 40))
        click(canvas, canvas.mapFromScene(wire.line().center()))
        assert canvas.selected_block() is canvas.block_item("top")

    def test_deleting_the_source_block_ends_wiring(self, canvas: BlockCanvas) -> None:
        click(canvas, port(canvas, "a", "Q", OUT))
        canvas.remove_block("a")
        QTest.mouseMove(canvas.viewport(), QPoint(50, 50))
        click(canvas, port(canvas, "b", "IN", IN))
        assert canvas.wires() == []

    def test_clear_forgets_a_selected_wire(self, canvas: BlockCanvas) -> None:
        wire = canvas.add_wire("a", "Q", "b", "IN")
        click(canvas, canvas.mapFromScene(wire.line().center()))
        canvas.clear()
        canvas.add_block("NOT", "d", QPointF(0, 0))
        click(canvas, port(canvas, "d", "Q", OUT))
        assert canvas._wiring == ("d", "Q")


class TestConstants:
    def _edit(self, window: CanvasWindow, block_id: str, pin: str) -> QLineEdit:
        window._properties.set_block(window._canvas.block_item(block_id))
        editor = window._properties._editors[pin][0]
        assert isinstance(editor, QLineEdit)
        return editor

    def test_comparator_takes_a_constant(self, window: CanvasWindow) -> None:
        item = window._canvas.add_block("GT", "gt")
        editor = self._edit(window, "gt", "IN2")
        assert editor.placeholderText() == "not set"
        editor.setText("-")
        assert item.parameters == {}
        editor.setText("-2.5")
        assert window._canvas.to_graph().block("gt").input("IN2").value == -2.5
        editor.clear()
        assert item.parameters == {}

    def test_wired_pin_cannot_be_edited(self, window: CanvasWindow) -> None:
        window._canvas.add_block("CTU", "count")
        window._canvas.add_block("GT", "gt")
        window._canvas.add_wire("count", "CV", "gt", "IN1")
        assert not self._edit(window, "gt", "IN1").isEnabled()
        assert self._edit(window, "gt", "IN2").isEnabled()

    def test_milliseconds_survive(self, window: CanvasWindow) -> None:
        item = window._canvas.add_block("TON", "t")
        window._properties.set_block(item)
        window._properties._editors["PT"][0].setValue(0.125)  # type: ignore[attr-defined]
        assert item.parameters["PT"] == 0.125


def test_typed_device_is_stored_and_survives_refresh(window: CanvasWindow) -> None:
    item = window._canvas.add_block("INPUT", "i")
    panel = window._properties
    panel.set_block(item)
    assert panel._device_combo is not None
    panel._device_combo.setEditText("My Keyboard")
    assert item.parameters["DEVICE"] == "My Keyboard"
    panel._refresh_devices(panel._device_combo)
    assert panel._device_combo.currentText() == "My Keyboard"
    panel._device_combo.setCurrentIndex(0)
    assert item.parameters["DEVICE"] == ""


class TestProjects:
    def test_layout_is_kept(self, window: CanvasWindow, tmp_path: Path) -> None:
        window._canvas.add_block("NOT", "a", QPointF(500, -300))
        assert window._save_to(tmp_path / "p.yaml")
        window._new()
        window._open_path(tmp_path / "p.yaml")
        assert window._canvas.block_item("a").pos() == QPointF(500, -300)

    def test_opened_diagram_is_in_view(self, window: CanvasWindow, tmp_path: Path) -> None:
        window._canvas.add_block("NOT", "a", QPointF(1500, 1500))
        assert window._save_to(tmp_path / "p.yaml")
        window._open_path(tmp_path / "p.yaml")
        canvas = window._canvas
        center = canvas.block_item("a").sceneBoundingRect().center()
        assert canvas.viewport().rect().contains(canvas.mapFromScene(center))

    def test_moving_a_block_is_a_change_but_does_not_stop_the_engine(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        window._dirty = False
        window._run_action.trigger()
        start = canvas.mapFromScene(QPointF(60, 10))
        drag(canvas, start, start + QPoint(40, 60))
        assert canvas.block_item("a").pos() != QPointF(0, 0)
        assert window._dirty
        assert window._timer is not None
        window._run_action.trigger()

    @pytest.mark.parametrize("answer", ["Cancel", "Discard"])
    def test_unsaved_changes_are_asked_about(
        self,
        window: CanvasWindow,
        canvas: BlockCanvas,
        monkeypatch: pytest.MonkeyPatch,
        answer: str,
    ) -> None:
        button = QMessageBox.StandardButton[answer]
        monkeypatch.setattr(window, "_ask_unsaved", lambda: button)
        kept = answer == "Cancel"
        assert window.close() is not kept
        window._new()
        assert bool(canvas.block_ids()) is kept

    def test_save_before_closing(
        self,
        window: CanvasWindow,
        canvas: BlockCanvas,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr(window, "_ask_unsaved", lambda: QMessageBox.StandardButton.Save)
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(tmp_path / "v1.2"), "")
        )
        assert window.close()
        assert len(load_project(tmp_path / "v1.2.yaml").blocks) == 3

    def test_unusable_file_leaves_everything_as_it_was(
        self,
        window: CanvasWindow,
        canvas: BlockCanvas,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        errors: list[str] = []
        monkeypatch.setattr(QMessageBox, "critical", lambda *args: errors.append(args[2]))
        path = tmp_path / "loop.yaml"
        path.write_text(
            "name: loop\nblocks: [{id: x, type: NOT}, {id: y, type: NOT}]\nwires:\n"
            "- {src_block: x, src_pin: Q, dst_block: y, dst_pin: IN}\n"
            "- {src_block: y, src_pin: Q, dst_block: x, dst_pin: IN}\n"
        )
        window._open_path(path)
        assert "cycle" in errors[0]
        assert canvas.block_ids() == ["a", "b", "c"]
        assert window._path is None

    def test_failed_save_as_keeps_the_old_path(
        self,
        window: CanvasWindow,
        canvas: BlockCanvas,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        monkeypatch.setattr(QMessageBox, "critical", lambda *_args: None)
        assert window._save_to(tmp_path / "good.yaml")
        (tmp_path / "file").touch()
        bad = str(tmp_path / "file" / "bad.yaml")
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: (bad, ""))
        assert not window._save_as()
        assert window._path == tmp_path / "good.yaml"

    def test_recent_entry_opens(self, window: CanvasWindow, tmp_path: Path) -> None:
        save_project(Project(name="p"), tmp_path / "p.yaml")
        window._recent.add(tmp_path / "p.yaml")
        window._refresh_recent_menu()
        window._recent_menu.actions()[0].trigger()
        assert window._path == tmp_path / "p.yaml"


class TestRunning:
    def test_closing_the_window_stops_the_engine(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        window._run_action.trigger()
        assert window._io is not None
        window.close()
        assert window._timer is None and window._io is None

    def test_timer_blocks_run(self, window: CanvasWindow, canvas: BlockCanvas, qtbot) -> None:  # type: ignore[no-untyped-def]
        canvas.add_block("TON", "t", parameters={"PT": 0.1})
        canvas.add_wire("a", "Q", "t", "IN")
        window._run_action.trigger()
        qtbot.waitUntil(lambda: canvas.block_item("t").pin_value(OUT, "Q") is True, timeout=3000)
        window._run_action.trigger()

    def test_missing_device_is_shown(self, window: CanvasWindow) -> None:
        window._canvas.add_block("INPUT", "i", parameters={"DEVICE": "Nope", "CODE": "KEY_Q"})
        window._run_action.trigger()
        assert "input device not found: Nope" in window.statusBar().currentMessage()
        window._run_action.trigger()

    def test_validate_reports_loops(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        canvas.add_wire("a", "Q", "b", "IN")
        canvas.add_wire("b", "Q", "a", "IN")
        window._validate()
        assert "cycle" in window.statusBar().currentMessage()


def test_palette_headers_are_readable(window: CanvasWindow) -> None:
    """The header background must really be painted, in the light theme too."""
    palette = window._palette
    header = palette.item(0)
    rect = palette.visualItemRect(header)
    pixel = palette.viewport().grab().toImage().pixelColor(rect.right() - 5, rect.center().y())
    assert pixel == header.background().color()
