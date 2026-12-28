"""The panel that edits the parameters of the selected block."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from functools import partial
from pathlib import Path

import numpy as np
from PySide6.QtCore import QLocale, Qt, Signal
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from input_automation.devices.discovery import DeviceInfo, list_devices
from input_automation.engine.block import Block
from input_automation.engine.registry import default_registry
from input_automation.gui.descriptions import PIN_DESCRIPTIONS
from input_automation.gui.items import BlockItem
from input_automation.gui.recording import InputRecorder
from input_automation.gui.region_picker import (
    PixelPickerDialog,
    RegionPickerDialog,
    grab_behind,
)
from input_automation.io.evdev import code_names
from input_automation.io.uinput import DEFAULT_DEVICE
from input_automation.project.pins import PinDType

# Suggested virtual uinput device names for OUTPUT blocks. Virtual output
# devices are created lazily by name (there is nothing to discover under
# /dev/input), so the config panel offers these presets plus free text.
OUTPUT_DEVICE_PRESETS = (DEFAULT_DEVICE, "virtual-mouse")

ANY_DEVICE_LABEL = "Any device"

# Choices per block type for string pins that only accept certain values.
CHOICES: dict[tuple[str, str], tuple[str, ...]] = {
    ("CAPTURE", "MODE"): ("color", "threshold", "template", "bar"),
    ("CAPTURE", "UNIT"): ("pixels", "percent"),
    ("REGION_COMPARE", "MODE"): ("diff", "shape", "template"),
}

_Value = bool | int | float | str


class PropertiesPanel(QWidget):
    """Editable parameters for the single block currently selected on the canvas.

    Shows an editor per input pin that can hold a constant. Editing a value
    updates the selected block item's :attr:`~BlockItem.parameters` and emits
    :attr:`parametersChanged` so the canvas can be re-validated / re-exported.
    """

    parametersChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._block: BlockItem | None = None
        self._recorder = InputRecorder(parent=self)
        self._record_slot: Callable[[str], None] | None = None
        self._fail_slot: Callable[[str], None] | None = None
        self._forget_rows()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._title = QLabel("No block selected")
        self._form = QFormLayout()

        # Scrollable container: the panel never stretches the dock beyond its
        # content and fits in limited vertical space (issue #14).
        container = QWidget()
        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(6, 6, 6, 6)
        container_layout.addWidget(self._title)
        container_layout.addLayout(self._form)
        container_layout.addStretch(1)

        self._scroll = QScrollArea()
        self._scroll.setWidget(container)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        layout.addWidget(self._scroll)

    def set_block(self, block: BlockItem | None) -> None:
        self._recorder.stop()
        self._disconnect_recorder()
        self._block = block
        self._rebuild()

    def stop_recording(self) -> None:
        """Close the input devices if a recording is still waiting."""
        self._recorder.stop()

    # -- building the form ------------------------------------------------

    def _forget_rows(self) -> None:
        """Drop all references to the widgets of the previously shown block."""
        self._editors: dict[str, tuple[QWidget, PinDType]] = {}
        self._devices: list[DeviceInfo] = []
        self._device_combo: QComboBox | None = None
        self._record_button: QPushButton | None = None
        self._record_status: QLabel | None = None
        self._mode_combo: QComboBox | None = None
        self._unit_combo: QComboBox | None = None
        self._region_edit: QLineEdit | None = None
        self._template_row: QWidget | None = None
        self._template_edit: QLineEdit | None = None
        self._reference_row: QWidget | None = None
        self._reference_edit: QLineEdit | None = None

    def _rebuild(self) -> None:
        while self._form.rowCount():
            self._form.removeRow(0)
        self._forget_rows()
        block = self._block
        if block is None:
            self._title.setText("No block selected")
            return
        self._title.setText(f"{block.type_name}  ·  {block.block_id}")
        template = default_registry.create(block.type_name, block.block_id)
        if block.type_name == "CAPTURE":
            self._mode_combo = self._add_choice_row(template, "MODE")
            self._add_region_row()
            self._unit_combo = self._add_choice_row(template, "UNIT")
            self._template_row, self._template_edit = self._add_file_row("TEMPLATE")
            self._add_editor_rows(template, "COLOR", "TOLERANCE", "LIMIT")
            self._show_only_in_template_mode(self._template_row, self._template_edit)
        elif block.type_name == "REGION_COMPARE":
            self._mode_combo = self._add_choice_row(template, "MODE")
            self._add_region_row()
            self._reference_row, self._reference_edit = self._add_file_row("REFERENCE")
            self._add_editor_rows(template, "TOLERANCE")
            self._show_only_in_template_mode(self._reference_row, self._reference_edit)
        elif block.type_name == "PIXEL_COLOR":
            self._add_editor_rows(template, *template.inputs)
            button = QPushButton("Pick pixel…")
            button.setToolTip("Click a pixel on the screen to fill in X, Y and COLOR")
            button.clicked.connect(self._pick_pixel)
            self._form.addRow(button)
        elif block.type_name in ("INPUT", "OUTPUT"):
            self._build_device_row(is_output=block.type_name == "OUTPUT")
            self._build_record_row(is_output=block.type_name == "OUTPUT")
            self._add_editor_rows(template, *(name for name in template.inputs if name != "DEVICE"))
            self._attach_code_completer()
        else:
            self._add_editor_rows(template, *template.inputs)

    def _parameter(self, name: str, default: object = "") -> object:
        assert self._block is not None
        return self._block.parameters.get(name, default)

    def _add_editor_rows(self, template: Block, *names: str) -> None:
        """Standard editors for the input pins ``names`` that can hold a constant."""
        for name in names:
            pin = template.input(name)
            if pin.value is None and pin.dtype is PinDType.BOOL:
                continue  # a signal to be wired, not a setting
            if pin.value is None:
                editor: QWidget = self._optional_editor(name, pin.dtype)
            else:
                editor = self._editor(name, pin.dtype, self._parameter(name, pin.value))
            self._disable_if_wired(name, editor)
            self._form.addRow(QLabel(name), editor)
            self._editors[name] = (editor, pin.dtype)

    def _add_choice_row(self, template: Block, name: str) -> QComboBox:
        combo = QComboBox()
        combo.addItems(CHOICES[template.type_name, name])
        combo.setCurrentText(str(self._parameter(name) or template.input(name).value))
        combo.setToolTip(PIN_DESCRIPTIONS[name])
        combo.currentTextChanged.connect(partial(self._set_value, name))
        self._form.addRow(QLabel(name), combo)
        return combo

    def _add_text_row(self, name: str, button: QPushButton) -> tuple[QWidget, QLineEdit]:
        """A text field with a button that helps to fill it."""
        edit = QLineEdit(str(self._parameter(name)))
        edit.setToolTip(PIN_DESCRIPTIONS[name])
        edit.textChanged.connect(partial(self._set_value, name))
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(edit, 1)
        layout.addWidget(button)
        self._form.addRow(QLabel(name), row)
        return row, edit

    def _add_region_row(self) -> None:
        button = QPushButton("Select region…")
        button.setToolTip("Drag a rectangle on the screen to define the region")
        button.clicked.connect(self._pick_region)
        _row, self._region_edit = self._add_text_row("REGION", button)

    def _add_file_row(self, name: str) -> tuple[QWidget, QLineEdit]:
        button = QPushButton("Browse…")
        button.setToolTip("Choose an image file")
        row, edit = self._add_text_row(name, button)

        def browse() -> None:
            path, _filter = QFileDialog.getOpenFileName(
                self, "Choose image", str(Path(edit.text()).parent), "Images (*.png *.jpg *.jpeg)"
            )
            if path:
                edit.setText(path)

        button.clicked.connect(browse)
        return row, edit

    def _show_only_in_template_mode(self, row: QWidget, edit: QLineEdit) -> None:
        assert self._mode_combo is not None

        def update(mode: str) -> None:
            self._form.setRowVisible(row, mode == "template")
            edit.setVisible(mode == "template")

        self._mode_combo.currentTextChanged.connect(update)
        update(self._mode_combo.currentText())

    # -- editors ----------------------------------------------------------

    def _editor(self, name: str, dtype: PinDType, value: object) -> QWidget:
        if dtype is PinDType.BOOL:
            checkbox = QCheckBox()
            checkbox.setChecked(bool(value))
            checkbox.setToolTip(f"Set the boolean value of input pin {name}")
            checkbox.toggled.connect(partial(self._set_value, name))
            return checkbox
        description = PIN_DESCRIPTIONS.get(name, f"Input pin {name}.")
        number = value if isinstance(value, (int, float)) else 0
        if dtype is PinDType.INT:
            spinbox = QSpinBox()
            spinbox.setRange(-2_147_483_648, 2_147_483_647)
            spinbox.setValue(int(number))
            spinbox.setToolTip(f"{name} (int) — {description}")
            spinbox.valueChanged.connect(partial(self._set_value, name))
            return spinbox
        if dtype is PinDType.FLOAT:
            float_spin = QDoubleSpinBox()
            float_spin.setDecimals(3)
            float_spin.setSingleStep(0.1)
            float_spin.setRange(-1e9, 1e9)
            float_spin.setValue(float(number))
            float_spin.setToolTip(f"{name} (float) — {description}")
            float_spin.valueChanged.connect(partial(self._set_value, name))
            return float_spin
        line_edit = QLineEdit(str(value if value is not None else ""))
        line_edit.setToolTip(f"{name} (string) — {description}")
        line_edit.textChanged.connect(partial(self._set_value, name))
        return line_edit

    def _optional_editor(self, name: str, dtype: PinDType) -> QLineEdit:
        """Editor for a pin that is normally wired but may hold a constant.

        Empty means "no constant", which a spin box could not express.
        """
        current = self._parameter(name, None)
        edit = QLineEdit("" if current is None else str(current))
        edit.setPlaceholderText("not set")
        edit.setToolTip(f"{name} ({dtype.value}) — constant used while the pin is not wired")
        if dtype is not PinDType.STRING:
            validator = QDoubleValidator(edit)
            validator.setLocale(QLocale.c())
            validator.setNotation(QDoubleValidator.Notation.StandardNotation)
            if dtype is PinDType.INT:
                validator.setDecimals(0)
            edit.setValidator(validator)

        def changed(text: str) -> None:
            if self._block is None:
                return
            if not text:
                self._block.parameters.pop(name, None)
                self.parametersChanged.emit()
                return
            with contextlib.suppress(ValueError):  # incomplete, such as "-"
                if dtype is PinDType.STRING:
                    self._set_value(name, text)
                else:
                    self._set_value(name, int(text) if dtype is PinDType.INT else float(text))

        edit.textChanged.connect(changed)
        return edit

    def _disable_if_wired(self, name: str, editor: QWidget) -> None:
        block = self._block
        source = block.source_of(name) if block is not None else None
        if source is not None:
            editor.setEnabled(False)
            editor.setToolTip(f"{name} gets its value from {source}")

    def _set_value(self, name: str, value: _Value) -> None:
        if self._block is None:
            return
        self._block.parameters[name] = value
        self.parametersChanged.emit()

    def _show_value(self, name: str, value: int | str) -> None:
        """Put ``value`` into the editor of pin ``name``, which also stores it."""
        editor = self._editors[name][0]
        if isinstance(editor, QSpinBox):
            editor.setValue(int(value))
        elif isinstance(editor, QLineEdit):
            editor.setText(str(value))

    def _attach_code_completer(self) -> None:
        """Suggest evdev code names (``KEY_A``, ``BTN_LEFT``, …) while typing."""
        editor = self._editors["CODE"][0]
        assert isinstance(editor, QLineEdit)
        completer = QCompleter(code_names(), editor)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        editor.setCompleter(completer)

    # -- picking from the screen ------------------------------------------

    def _grab_screen(self) -> np.ndarray | None:
        try:
            return grab_behind(self.window())
        except Exception as exc:  # noqa: BLE001 - no backend works on this desktop
            QMessageBox.warning(self, "Screen capture", str(exc))
            return None

    def _pick_pixel(self) -> None:
        """Let the user click a pixel and write X/Y/COLOR to the block."""
        frame = self._grab_screen()
        if frame is None:
            return
        dialog = PixelPickerDialog(frame, self)
        picked = dialog.pixel() if dialog.exec() == QDialog.DialogCode.Accepted else None
        if picked is None:
            return
        x, y, b, g, r = picked
        self._show_value("X", x)
        self._show_value("Y", y)
        self._show_value("COLOR", f"{b},{g},{r}")

    def _pick_region(self) -> None:
        """Let the user drag a rectangle and write it to REGION."""
        frame = self._grab_screen()
        if frame is None or self._region_edit is None:
            return
        dialog = RegionPickerDialog(frame, self)
        rect = dialog.region() if dialog.exec() == QDialog.DialogCode.Accepted else None
        if rect is None:
            return
        self._region_edit.setText(f"{rect.x()},{rect.y()},{rect.width()},{rect.height()}")
        if self._unit_combo is not None:
            self._unit_combo.setCurrentText("pixels")  # what the picker returns

    # -- device selection -------------------------------------------------

    def _build_device_row(self, *, is_output: bool) -> None:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(6)
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(combo, 1)
        if is_output:
            combo.setToolTip("Name of the virtual device; it exists while the project runs.")
            for name in OUTPUT_DEVICE_PRESETS:
                combo.addItem(name, name)
        else:
            combo.setToolTip("Input device to read: a name, or a path like /dev/input/event0.")
            self._populate_devices(combo)
            refresh = QPushButton("Refresh")
            refresh.setToolTip("Look for newly connected devices")
            refresh.clicked.connect(lambda: self._refresh_devices(combo))
            layout.addWidget(refresh)
        self._show_device(combo, str(self._parameter("DEVICE")))
        combo.editTextChanged.connect(lambda _text: self._device_edited(combo))
        self._device_combo = combo
        self._form.addRow(QLabel("Device"), row)

    def _device_edited(self, combo: QComboBox) -> None:
        text = combo.currentText()
        index = combo.findText(text, Qt.MatchFlag.MatchExactly)
        self._set_value("DEVICE", str(combo.itemData(index)) if index >= 0 else text.strip())

    @staticmethod
    def _show_device(combo: QComboBox, device: str) -> None:
        """Show ``device`` exactly as stored; empty is the first entry, the default."""
        index = combo.findData(device) if device else 0
        if index >= 0:
            combo.setCurrentIndex(index)
        else:
            combo.setCurrentIndex(-1)
            combo.setEditText(device)

    def _refresh_devices(self, combo: QComboBox) -> None:
        device = str(self._parameter("DEVICE"))
        combo.blockSignals(True)
        self._populate_devices(combo)
        self._show_device(combo, device)
        combo.blockSignals(False)

    def _populate_devices(self, combo: QComboBox) -> None:
        """One entry per device name.

        Names are stored rather than paths: ``/dev/input/eventN`` numbers
        change with every reboot. Hardware often shows up as several devices
        of the same name; they are read together.
        """
        combo.clear()
        combo.addItem(ANY_DEVICE_LABEL, "")
        self._devices = list_devices()
        kinds: dict[str, set[str]] = {}
        for info in self._devices:
            kinds.setdefault(info.name, set()).update(info.kinds)
        for name, found in kinds.items():
            combo.addItem(f"{name} [{', '.join(sorted(found))}]", name)

    def _device_paths(self) -> list[str] | None:
        """Where to listen for a recording; ``None`` means everywhere."""
        device = str(self._parameter("DEVICE"))
        if not device or self._block is None or self._block.type_name != "INPUT":
            return None  # an output's virtual device has no keys to press
        return [info.path for info in self._devices if info.name == device] or [device]

    # -- recording a key --------------------------------------------------

    def _disconnect_recorder(self) -> None:
        """Disconnect recording slots so callbacks never touch deleted widgets.

        The recorder outlives a single properties-panel build (it is parented
        to the panel, not to the record row). Without this, a ``recorded`` /
        ``failed`` signal delivered after ``_rebuild()`` removes the record row
        invokes closures holding already-deleted ``QPushButton``/``QLabel``
        objects, raising ``RuntimeError: ... already deleted``.
        """
        if self._record_slot is not None:
            with contextlib.suppress(TypeError):  # not currently connected
                self._recorder.recorded.disconnect(self._record_slot)
            self._record_slot = None
        if self._fail_slot is not None:
            with contextlib.suppress(TypeError):  # not currently connected
                self._recorder.failed.disconnect(self._fail_slot)
            self._fail_slot = None

    def _build_record_row(self, *, is_output: bool) -> None:
        button = QPushButton("Record key/button…")
        button.setToolTip(
            "Press the key or button to send, and its name is filled in as CODE"
            if is_output
            else "Press a key or button on the selected device, and its name is filled in as CODE"
        )
        status = QLabel("")
        status.setWordWrap(True)
        # Let the active palette supply the text color so the status label
        # follows the light/dark theme instead of a hardcoded hex color
        # (issue #20 acceptance: no hardcoded hex in GUI painting code).
        status.setStyleSheet("font-size: 11px;")
        self._record_button = button
        self._record_status = status

        def start_recording() -> None:
            button.setEnabled(False)
            status.setText("recording… press a key or button")
            # The window sees the key press too: it must not end up in a text field.
            self.setFocus()
            self._recorder.start(self._device_paths())

        def on_recorded(code_name: str) -> None:
            # A queued signal may arrive after _rebuild() deleted these widgets.
            if self._record_button is not button:
                return
            button.setEnabled(True)
            status.setText(f"recorded {code_name}")
            self._show_value("CODE", code_name)

        def on_failed(message: str) -> None:
            if self._record_button is not button:
                return
            button.setEnabled(True)
            status.setText(f"record failed: {message}")

        button.clicked.connect(start_recording)
        self._record_slot = on_recorded
        self._fail_slot = on_failed
        self._recorder.recorded.connect(on_recorded)
        self._recorder.failed.connect(on_failed)

        row = QWidget()
        layout = QVBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(button)
        layout.addWidget(status)
        self._form.addRow(QLabel("Record"), row)
