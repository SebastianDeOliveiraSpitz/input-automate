"""Readable names, the Adwaita look, and what the header bar and sidebars do."""

import re
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, QSettings, Qt
from PySide6.QtGui import QKeyEvent, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from input_automation.engine.registry import default_registry
from input_automation.engine.wires import WireGraphError
from input_automation.gui import icons, properties, theme
from input_automation.gui.canvas import BlockCanvas
from input_automation.gui.descriptions import (
    _BLOCK_STYLES,
    BLOCK_DESCRIPTIONS,
    BLOCK_GROUPS,
    block_name,
    format_value,
    pin_title,
)
from input_automation.gui.palette import TYPE_ROLE
from input_automation.gui.window import CanvasWindow
from input_automation.project.pins import PinDirection

OUT, IN = PinDirection.OUTPUT, PinDirection.INPUT


@pytest.fixture
def window(qtbot, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CanvasWindow:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(properties, "list_devices", lambda: [])
    window = CanvasWindow(settings=QSettings(str(tmp_path / "g.ini"), QSettings.Format.IniFormat))
    qtbot.addWidget(window)
    window.show()
    return window


@pytest.fixture
def canvas(window: CanvasWindow) -> BlockCanvas:
    return window._canvas


class TestNames:
    @pytest.mark.parametrize("type_name", default_registry.names())
    def test_every_block_is_presented(self, type_name: str) -> None:
        assert _BLOCK_STYLES[type_name].group in BLOCK_GROUPS
        assert type_name in BLOCK_DESCRIPTIONS
        assert type_name in icons._ICONS

    @pytest.mark.parametrize(
        ("block_id", "name"),
        [("TON1", "On Delay 1"), ("my_timer", "my timer"), ("TONIC", "TONIC"), ("TON", "TON")],
    )
    def test_block_name(self, block_id: str, name: str) -> None:
        assert block_name("TON", block_id) == name

    @pytest.mark.parametrize(
        ("pin", "value", "text"),
        [
            ("PT", 0.5, "0.5 s"),
            ("ET", 0.20714, "0.21 s"),
            ("IN2", 3.0, "3"),
            ("CODE", "KEY_F10", "F10"),
            ("CODE", "KEY_VOLUMEDOWN", "Volume down"),
            ("CODE", "KEY_LEFT", "Left"),
            ("CODE", "BTN_LEFT", "Left button"),
            ("CODE", "ABS_X", "ABS_X"),
        ],
    )
    def test_format_value(self, pin: str, value: object, text: str) -> None:
        assert format_value(pin, value) == text

    def test_pins_are_named_by_role(self) -> None:
        assert pin_title("OUTPUT", "Q") == "Press"
        assert pin_title("AND", "Q") == "Output"


class TestPalette:
    def _visible(self, window: CanvasWindow) -> list[str]:
        items = [window._palette.item(i) for i in range(window._palette.count())]
        return [item.text() for item in items if not item.isHidden()]

    def test_search_by_name_or_plc_name(self, window: CanvasWindow) -> None:
        for text in ("on delay", "TON:"):
            window._sidebar.search.setText(text)
            assert self._visible(window) == ["Time and Counting", "On Delay"]
        window._sidebar.search.clear()
        assert len(self._visible(window)) == window._palette.count()

    def test_double_clicked_blocks_do_not_cover_each_other(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        item = window._palette.findItems("Clock", Qt.MatchFlag.MatchExactly)[0]
        assert item.data(TYPE_ROLE) == "CLK"
        window._palette.itemActivated.emit(item)
        window._palette.itemActivated.emit(item)
        assert canvas.block_ids() == ["CLK1", "CLK2"]
        assert canvas.block_item("CLK1").pos() != canvas.block_item("CLK2").pos()
        assert canvas.selected_block() is canvas.block_item("CLK2")


class TestBlocks:
    def test_rare_settings_stay_out_of_the_way(self, canvas: BlockCanvas) -> None:
        item = canvas.add_block("TON", "t")
        height = item.rect().height()
        item.parameters["DT"] = 0.1
        canvas.parameters_changed()
        assert item.rect().height() > height

    def test_text_settings_have_no_port(self, canvas: BlockCanvas) -> None:
        item = canvas.add_block("INPUT", "i")
        assert item.port_at(item.port_rect("CODE", IN).center()) is None
        assert item.port_at(item.port_rect("Q", OUT).center()) == ("Q", OUT)

    def test_pins_that_fit_are_marked_while_wiring(self, canvas: BlockCanvas) -> None:
        for block_id, kind in (("a", "NOT"), ("b", "NOT"), ("t", "TON")):
            canvas.add_block(kind, block_id)
        timer = canvas.block_item("t")
        assert not canvas.accepts_wire("t", timer.input_pin("IN"), IN)
        canvas._start_wiring("a", "Q")
        assert canvas.accepts_wire("t", timer.input_pin("IN"), IN)
        assert not canvas.accepts_wire("t", timer.input_pin("PT"), IN)  # a number
        assert not canvas.accepts_wire("a", canvas.block_item("a").input_pin("IN"), IN)

    def test_wrong_kind_of_signal_is_explained(self, canvas: BlockCanvas, qtbot) -> None:  # type: ignore[no-untyped-def]
        canvas.add_block("NOT", "a")
        canvas.add_block("GT", "g")
        with qtbot.waitSignal(canvas.wiringRefused) as refused:
            canvas._connect("a", "Q", "g", "IN1")
        assert refused.args == ["“Output” gives on or off, but “Input 1” needs a number"]

    def test_wires_light_up_only_while_running(
        self, window: CanvasWindow, canvas: BlockCanvas
    ) -> None:
        canvas.add_block("NOT", "a")
        canvas.add_block("NOT", "b")
        wire = canvas.add_wire("a", "Q", "b", "IN")
        window._run_action.trigger()
        assert wire.pen().color() == theme.colors().live
        window._run_action.trigger()
        assert wire.pen().color() != theme.colors().live


class TestRename:
    def test_wires_and_settings_survive(self, window: CanvasWindow, canvas: BlockCanvas) -> None:
        canvas.add_block("NOT", "a")
        canvas.add_block("TON", "TON1", parameters={"PT": 3.0})
        canvas.add_block("NOT", "c")
        canvas.add_wire("a", "Q", "TON1", "IN")
        canvas.add_wire("TON1", "Q", "c", "IN")
        canvas.block_item("TON1").setSelected(True)
        name = window._properties._name
        assert name.text() == "On Delay 1"
        name.selectAll()
        QTest.keyClicks(name, "wait a bit")
        QTest.keyClick(name, Qt.Key.Key_Return)
        assert canvas.block_ids() == ["a", "wait_a_bit", "c"]
        assert set(canvas.wires()) == {
            ("a", "Q", "wait_a_bit", "IN"),
            ("wait_a_bit", "Q", "c", "IN"),
        }
        assert canvas.to_graph().block("wait_a_bit").input("PT").value == 3.0
        assert name.text() == "wait a bit"

    @pytest.mark.parametrize("name", ["", "2nd", "a/b", "b"])
    def test_unusable_names_are_refused(self, canvas: BlockCanvas, name: str) -> None:
        canvas.add_block("NOT", "a")
        canvas.add_block("NOT", "b")
        with pytest.raises(WireGraphError):
            canvas.rename_block("a", name)
        assert canvas.block_ids() == ["a", "b"]


class TestWindow:
    def test_header_shows_project_and_state(self, window: CanvasWindow, tmp_path: Path) -> None:
        header = window._header
        assert (header._title.text(), header._subtitle.text()) == ("New Project", "Not saved yet")
        window._canvas.add_block("NOT", "a")
        assert header._subtitle.text() == "Unsaved changes"
        assert window._save_to(tmp_path / "lights.yaml")
        assert (header._title.text(), header._subtitle.text()) == ("lights", str(tmp_path))

    def test_shortcuts_are_unique(self, window: CanvasWindow) -> None:
        keys = [a.shortcut().toString() for a in window.actions() if not a.shortcut().isEmpty()]
        assert len(keys) == len(set(keys)) > 10

    def test_shortcuts_rest_while_recording(self, window: CanvasWindow) -> None:
        panel = window._properties
        press = (QEvent.Type.ShortcutOverride, Qt.Key.Key_F5, Qt.KeyboardModifier.NoModifier)
        for recording in (True, False):
            panel._recording = recording
            event = QKeyEvent(*press)
            event.ignore()
            panel.event(event)
            assert event.isAccepted() is recording

    def test_search_shortcut_opens_the_sidebar(self, window: CanvasWindow) -> None:
        window._view_palette_act.setChecked(False)
        search = next(a for a in window.actions() if a.shortcut() == QKeySequence("Ctrl+F"))
        search.trigger()
        assert window._palette_dock.isVisible()

    def test_edges_resize_unless_maximized(self, window: CanvasWindow) -> None:
        corner = QPointF(window.width() - 1, window.height() - 1)
        assert window._edges_at(corner) == Qt.Edge.RightEdge | Qt.Edge.BottomEdge
        assert not window._edges_at(QPointF(100, 100))
        window.showMaximized()
        assert not window._edges_at(QPointF(0, 0))


class TestLook:
    def test_scheme_can_be_switched_and_is_remembered(self, window: CanvasWindow) -> None:
        window._choose_scheme(theme.DARK)
        assert theme.colors().dark
        assert window._settings.value(theme.THEME_SETTING_KEY) == "dark"
        window._choose_scheme(theme.LIGHT)
        assert not theme.colors().dark

    def test_images_of_the_style_sheet_exist(self) -> None:
        for dark in (True, False):
            urls = re.findall(r'url\("(.*?)"\)', theme._style_sheet(theme._scheme(dark, "blue")))
            assert urls and all(Path(url).is_file() for url in urls)

    @pytest.mark.parametrize("dark", [True, False])
    @pytest.mark.parametrize("hue", list(theme._HUES))
    def test_text_is_readable(self, dark: bool, hue: str) -> None:
        """At least the contrast WCAG asks for (4.5 for text)."""

        def luminance(color) -> float:  # type: ignore[no-untyped-def]
            parts = (color.redF(), color.greenF(), color.blueF())
            r, g, b = (p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        scheme = theme._scheme(dark, hue)
        for color in (scheme.hue(hue), scheme.text):
            light, low = sorted((luminance(color), luminance(scheme.card)), reverse=True)
            assert (light + 0.05) / (low + 0.05) >= 4.5

    def test_application_uses_the_sheet(self, window: CanvasWindow) -> None:
        app = QApplication.instance()
        assert isinstance(app, QApplication)
        assert "QToolButton" in app.styleSheet()
