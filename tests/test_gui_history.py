"""Undo, redo and the clipboard, used the way a person does."""

from collections.abc import Callable
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QAbstractSpinBox, QMenu

from input_automation.gui import properties
from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.window import CanvasWindow
from input_automation.project.pins import PinDirection

LEFT, CTRL = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier
README = (Path(__file__).parent.parent / "README.md").read_text()


@pytest.fixture
def make_window(qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], CanvasWindow]:  # type: ignore[no-untyped-def]  # noqa: E501
    monkeypatch.setattr(properties, "list_devices", lambda: [])

    def make() -> CanvasWindow:
        settings = QSettings(str(tmp_path / "g.ini"), QSettings.Format.IniFormat)
        window = CanvasWindow(settings=settings)
        qtbot.addWidget(window)
        window.show()
        window.activateWindow()
        return window

    return make


@pytest.fixture
def window(make_window: Callable[[], CanvasWindow]) -> CanvasWindow:
    """A saved diagram a -> t -> b."""
    window = make_window()
    canvas = window._canvas
    canvas.add_block("NOT", "a", QPointF(0, 0))
    canvas.add_block("TON", "t", QPointF(240, 0), {"PT": 2.0})
    canvas.add_block("NOT", "b", QPointF(480, 0))
    canvas.add_wire("a", "Q", "t", "IN")
    canvas.add_wire("t", "Q", "b", "IN")
    window._document_is_saved()
    window._history.reset()
    return window


@pytest.fixture
def canvas(window: CanvasWindow) -> BlockCanvas:
    return window._canvas


def settle() -> None:
    QTest.qWait(1)


class TestUndo:
    def test_deleting_a_block_is_one_step(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        before = canvas.state()
        canvas.block_item("t").setSelected(True)
        canvas.delete_selected()
        settle()
        assert canvas.wires() == []
        window._undo_act.trigger()
        assert canvas.state() == before
        assert not window._undo_button.isEnabled()
        window._redo_act.trigger()
        assert canvas.block_ids() == ["a", "b"]
        assert not window._redo_button.isEnabled()

    def test_steps_in_order(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        states = [canvas.state()]
        for change in (
            lambda: canvas.add_block("AND", "new"),
            lambda: canvas.add_wire("b", "Q", "new", "IN1"),
            lambda: canvas.rename_block("t", "wait"),
        ):
            change()
            settle()
            states.append(canvas.state())
        for state in reversed(states[:-1]):
            window._undo_act.trigger()
            assert canvas.state() == state
        for state in states[1:]:
            window._redo_act.trigger()
            assert canvas.state() == state

    def test_a_new_change_ends_redo(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        canvas.add_block("AND", "x")
        settle()
        window._undo_act.trigger()
        canvas.add_block("OR", "y")
        settle()
        assert not window._history.can_redo()
        window._undo_act.trigger()
        assert canvas.block_ids() == ["a", "t", "b"]

    def test_undo_right_after_a_change(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        canvas.add_block("AND", "x")
        window._undo_act.trigger()  # before the event loop ran
        assert canvas.block_ids() == ["a", "t", "b"]

    def test_moving_back_leaves_the_engine_running(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        window._run_action.trigger()
        start = canvas.mapFromScene(QPointF(100, 15))
        QTest.mousePress(canvas.viewport(), LEFT, pos=start)
        QTest.mouseMove(canvas.viewport(), start + QPoint(30, 50))
        QTest.mouseMove(canvas.viewport(), start + QPoint(40, 100))
        QTest.mouseRelease(canvas.viewport(), LEFT, pos=start + QPoint(40, 100))
        settle()
        assert canvas.block_item("a").pos() != QPointF(0, 0)
        window._undo_act.trigger()
        assert canvas.block_item("a").pos() == QPointF(0, 0)
        assert window._timer is not None
        window._run_action.trigger()

    def test_typing_is_one_step_even_with_focus_in_the_field(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.block_item("t").setSelected(True)
        field = window._properties._editors["PT"][0]
        assert isinstance(field, QAbstractSpinBox)
        field.setFocus()
        field.selectAll()
        for key in "12.5":
            QTest.keyClicks(field, key)
            settle()
        assert canvas.block_item("t").parameters["PT"] == 12.5
        QTest.keyClick(field, Qt.Key.Key_Z, CTRL)
        assert canvas.block_item("t").parameters["PT"] == 2.0
        assert canvas.selected_block() is canvas.block_item("t")
        assert window._properties._block is canvas.block_item("t")
        assert window._properties._editors["PT"][0].value() == 2.0  # type: ignore[attr-defined]

    def test_edits_after_a_pause_are_separate(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        now = [0.0]
        window._history._clock = lambda: now[0]
        for value in (3.0, 4.0, 5.0):
            canvas.block_item("t").parameters["PT"] = value
            canvas.parameters_changed()
            settle()
            now[0] += 1.0 if value == 3.0 else 10.0
        window._undo_act.trigger()
        assert canvas.block_item("t").parameters["PT"] == 4.0
        window._undo_act.trigger()
        assert canvas.block_item("t").parameters["PT"] == 2.0

    def test_undoing_everything_is_not_an_unsaved_change(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.add_block("AND", "x")
        settle()
        assert window._dirty
        window._undo_act.trigger()
        assert not window._dirty
        window._redo_act.trigger()
        assert window._dirty

    def test_opening_a_file_starts_over(
        self, window: CanvasWindow, canvas: BlockCanvas, tmp_path: Path
    ) -> None:
        assert window._save_to(tmp_path / "p.yaml")
        canvas.add_block("AND", "x")
        settle()
        window._open_path(tmp_path / "p.yaml")
        settle()
        assert not window._history.can_undo()
        assert not window._dirty


class TestClipboard:
    def _press(self, canvas: BlockCanvas, key: Qt.Key) -> None:
        canvas.setFocus()
        QTest.keyClick(canvas, key, CTRL)
        settle()

    def test_copy_and_paste_with_wires_and_settings(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.select_blocks(["a", "t"])
        self._press(canvas, Qt.Key.Key_C)
        self._press(canvas, Qt.Key.Key_V)
        assert canvas.block_ids() == ["a", "t", "b", "a_2", "t_2"]
        assert ("a_2", "Q", "t_2", "IN") in canvas.wires()
        assert len(canvas.wires()) == 3  # the wire to b is not copied
        assert canvas.block_item("t_2").parameters["PT"] == 2.0
        assert canvas.selected_block_ids() == ["a_2", "t_2"]
        distance = canvas.block_item("t_2").pos() - canvas.block_item("a_2").pos()
        assert distance == QPointF(240, 0)
        self._press(canvas, Qt.Key.Key_V)
        places = [(p.x(), p.y()) for p in canvas.positions().values()]
        assert len(places) == len(set(places)) == 7
        for _ in range(2):  # each paste is one step
            window._undo_act.trigger()
        assert canvas.block_ids() == ["a", "t", "b"]

    def test_cut_and_paste_restores(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        before = canvas.state()
        canvas.select_blocks(canvas.block_ids())
        self._press(canvas, Qt.Key.Key_X)
        assert canvas.block_ids() == []
        self._press(canvas, Qt.Key.Key_V)
        after = canvas.state()
        assert (after.wires, [b[:3] for b in after.blocks]) == (
            before.wires,
            [b[:3] for b in before.blocks],
        )

    def test_duplicate_leaves_the_clipboard_alone(self, canvas: BlockCanvas) -> None:
        QGuiApplication.clipboard().setText("precious")
        canvas.add_block("TON", "TON1")
        canvas.select_blocks(["TON1"])
        self._press(canvas, Qt.Key.Key_D)
        assert "TON2" in canvas.block_ids()
        assert QGuiApplication.clipboard().text() == "precious"

    def test_paste_into_another_window_is_in_view(
        self, window: CanvasWindow, make_window: Callable[[], CanvasWindow]
    ) -> None:
        window._canvas.block_item("a").setPos(QPointF(1800, 1800))
        window._canvas.select_blocks(["a"])
        window._copy()
        other = make_window()
        other._paste()
        view = other._canvas
        middle = view.block_item("a").sceneBoundingRect().center()
        assert view.viewport().rect().contains(view.mapFromScene(middle))

    def test_project_text_can_be_pasted(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        text = README.split("```yaml\n")[1].split("```")[0]
        QGuiApplication.clipboard().setText(text)
        window._paste()
        assert canvas.block_ids()[3:] == ["q", "delay", "f12"]

    @pytest.mark.parametrize(
        "text", ["", "hello", "a: [", "name: x", "name: x\nblocks: [{id: a, type: NOPE}]"]
    )
    def test_other_text_is_refused(
        self, window: CanvasWindow, canvas: BlockCanvas, text: str
    ) -> None:
        before = canvas.state()
        QGuiApplication.clipboard().setText(text)
        window._paste()
        assert canvas.state() == before
        assert "no blocks in the clipboard" in window._toast.text()

    def test_copy_without_selection_is_explained(self, window: CanvasWindow) -> None:
        window._copy()
        assert "Select one or more blocks" in window._toast.text()

    def test_name_field_keeps_its_own_copy_and_paste(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.select_blocks(["t"])
        name = window._properties._name
        name.setFocus()
        name.selectAll()
        QTest.keyClick(name, Qt.Key.Key_C, CTRL)
        assert QGuiApplication.clipboard().text() == "t"

    def test_context_menu_offers_what_is_possible(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        def offered() -> list[str]:
            menu = [m for m in window.findChildren(QMenu) if window._all_act in m.actions()][-1]
            texts = [action.text() for action in menu.actions() if action.text()]
            menu.close()
            settle()
            return texts

        window._show_canvas_menu(QPoint(10, 10))
        assert offered() == ["Paste", "Select All"]
        canvas.select_blocks(["a"])
        window._show_canvas_menu(QPoint(10, 10))
        assert offered() == ["Cut", "Copy", "Paste", "Duplicate", "Delete", "Select All"]

    def test_pins_stay_wireable_after_undo(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        canvas.add_block("AND", "x", QPointF(720, 0))
        settle()
        window._undo_act.trigger()
        window._redo_act.trigger()
        target = canvas.block_item("x").port_scene_pos("IN1", PinDirection.INPUT)
        assert canvas.ports_at(target) == [("x", "IN1", PinDirection.INPUT)]
