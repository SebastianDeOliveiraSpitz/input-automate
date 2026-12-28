"""The panel that edits the parameters of the selected block."""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from functools import partial
from typing import Any

from PySide6.QtCore import (
    Qt,
    Signal,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from input_automation.devices.discovery import list_devices
from input_automation.engine.registry import default_registry
from input_automation.gui.descriptions import PIN_DESCRIPTIONS
from input_automation.gui.items import BlockItem
from input_automation.gui.recording import InputRecorder
from input_automation.gui.region_picker import PixelPickerDialog, RegionPickerDialog
from input_automation.io.evdev import code_names
from input_automation.project.pins import PinDType

# Suggested virtual uinput device names for OUTPUT blocks. Virtual output
# devices are created lazily by name (there is nothing to discover under
# /dev/input), so the config panel offers these presets plus free text.
OUTPUT_DEVICE_PRESETS = ("virtual-keyboard", "virtual-mouse")


# Capture block configuration shown in the properties panel (issue #18).
CAPTURE_MODES = ("color", "threshold", "template", "bar")
CAPTURE_UNITS = ("pixels", "percent")
REGION_COMPARE_MODES = ("diff", "shape", "template")


class PropertiesPanel(QWidget):
    """Editable parameters for the single block currently selected on the canvas.

    Shows one editor per input pin that carries a default value (e.g. a TON
    block's ``PT`` or a CTU block's ``PV``). Editing a value updates the
    selected block item's :attr:`~BlockItem.parameters` and emits
    :attr:`parametersChanged` so the canvas can be re-validated / re-exported.
    """

    parametersChanged = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._block: BlockItem | None = None
        self._editors: dict[str, tuple[QWidget, PinDType]] = {}
        self._device_combo: QComboBox | None = None
        self._record_button: QPushButton | None = None
        self._record_status: QLabel | None = None
        self._recorder = InputRecorder(parent=self)
        self._record_slot: Callable[[str], None] | None = None
        self._fail_slot: Callable[[str], None] | None = None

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

    def _rebuild(self) -> None:
        while self._form.count():
            self._form.removeRow(0)
        self._editors.clear()

        if self._block is None:
            self._title.setText("No block selected")
            self._record_button = None
            self._record_status = None
            self._device_combo = None
            return

        self._title.setText(f"{self._block.type_name}  ·  {self._block.block_id}")
        template = default_registry.create(self._block.type_name, self._block.block_id)
        parameters = dict(self._block.parameters)
        is_input = self._block.type_name == "INPUT"
        is_output = self._block.type_name == "OUTPUT"
        is_configurable = is_input or is_output
        self._capture = self._block.type_name == "CAPTURE"
        self._pixel_color = self._block.type_name == "PIXEL_COLOR"
        self._region_compare = self._block.type_name == "REGION_COMPARE"
        capture_like = self._capture or self._pixel_color or self._region_compare
        if not is_configurable and not capture_like:
            # Only INPUT/OUTPUT blocks expose device selection / recording;
            # drop any stale references from a previously shown block.
            self._record_button = None
            self._record_status = None
            self._device_combo = None
        self._mode_combo: QComboBox | None = None
        self._template_row: QWidget | None = None
        self._template_edit: QLineEdit | None = None
        self._region_edit: QLineEdit | None = None
        self._reference_row: QWidget | None = None
        self._reference_edit: QLineEdit | None = None

        if self._capture:
            self._build_capture_rows(template, parameters)
        elif self._pixel_color:
            self._build_pixel_color_rows(template, parameters)
        elif self._region_compare:
            self._build_region_compare_rows(template, parameters)
        else:
            for name, pin in template.inputs.items():
                if pin.value is None:  # no default -> not a configurable parameter
                    continue
                if is_configurable and name == "DEVICE":
                    continue  # replaced by the device picker row below
                editor = self._editor(name, pin.dtype, parameters.get(name, pin.value))
                if (
                    is_configurable
                    and name == "CODE"
                    and isinstance(editor, QLineEdit)
                ):
                    self._attach_code_completer(editor)
                self._form.addRow(QLabel(name), editor)
                self._editors[name] = (editor, pin.dtype)
            if is_configurable:
                self._build_device_row(parameters, is_output=is_output)
                self._build_record_row()

    def _build_capture_rows(
        self, template: Any, parameters: dict[str, Any]
    ) -> None:
        """Properties rows for a CAPTURE block (issue #18, Layer 4).

        MODE is a combobox over all four measurement modes; TEMPLATE is shown
        only in template mode; REGION gains a "Select region…" picker button.
        """
        assert self._block is not None

        # MODE combobox: color / threshold / template / bar.
        mode_combo = QComboBox()
        mode_combo.addItems(CAPTURE_MODES)
        mode_combo.setCurrentText(
            str(parameters.get("MODE") or template.inputs["MODE"].value or "color")
        )
        mode_combo.setToolTip(PIN_DESCRIPTIONS["MODE"])

        region_edit = QLineEdit(str(parameters.get("REGION") or ""))
        region_edit.setToolTip(PIN_DESCRIPTIONS["REGION"])

        pick_button = QPushButton("Select region…")
        pick_button.setToolTip(
            "Grab a full-screen frame and drag a rectangle to define the region"
        )

        unit_combo = QComboBox()
        unit_combo.addItems(CAPTURE_UNITS)
        unit_combo.setCurrentText(
            str(parameters.get("UNIT") or template.inputs["UNIT"].value or "pixels")
        )
        unit_combo.setToolTip(PIN_DESCRIPTIONS["UNIT"])

        template_edit = QLineEdit(str(parameters.get("TEMPLATE") or ""))
        template_edit.setToolTip(PIN_DESCRIPTIONS["TEMPLATE"])

        def on_mode_changed(text: str) -> None:
            self._set_value("MODE", text)
            self._set_template_visibility(text == "template")

        mode_combo.currentTextChanged.connect(on_mode_changed)
        region_edit.textChanged.connect(partial(self._set_value, "REGION"))
        pick_button.clicked.connect(self._pick_region)
        unit_combo.currentTextChanged.connect(partial(self._set_value, "UNIT"))
        template_edit.textChanged.connect(partial(self._set_value, "TEMPLATE"))

        self._mode_combo = mode_combo
        self._region_edit = region_edit
        self._template_edit = template_edit

        self._form.addRow(QLabel("MODE"), mode_combo)

        region_row = QWidget()
        region_layout = QHBoxLayout(region_row)
        region_layout.setContentsMargins(0, 0, 0, 0)
        region_layout.addWidget(region_edit, 1)
        region_layout.addWidget(pick_button)
        self._form.addRow(QLabel("REGION"), region_row)

        self._form.addRow(QLabel("UNIT"), unit_combo)

        template_row = QWidget()
        template_layout = QHBoxLayout(template_row)
        template_layout.setContentsMargins(0, 0, 0, 0)
        template_layout.addWidget(template_edit, 1)
        self._template_row = template_row
        self._form.addRow(QLabel("TEMPLATE"), template_row)

        # COLOR / TOLERANCE / LIMIT use the standard editors.
        for name in ("COLOR", "TOLERANCE", "LIMIT"):
            pin = template.inputs[name]
            editor = self._editor(name, pin.dtype, parameters.get(name, pin.value))
            self._form.addRow(QLabel(name), editor)
            self._editors[name] = (editor, pin.dtype)

        self._set_template_visibility(mode_combo.currentText() == "template")

    def _set_template_visibility(self, show: bool) -> None:
        if self._template_row is not None:
            self._template_row.setVisible(show)
        if self._template_edit is not None:
            self._template_edit.setVisible(show)

    def _set_reference_visibility(self, show: bool) -> None:
        if self._reference_row is not None:
            self._reference_row.setVisible(show)
        if self._reference_edit is not None:
            self._reference_edit.setVisible(show)

    def _build_pixel_color_rows(
        self, template: Any, parameters: dict[str, Any]
    ) -> None:
        """Properties rows for a PIXEL COLOR block (issue #18).

        Standard editors for X/Y/COLOR/TOLERANCE plus a "Pick pixel…"
        button that grabs a full-screen frame and opens the pixel picker.
        """
        assert self._block is not None

        for name in ("X", "Y", "COLOR", "TOLERANCE"):
            pin = template.inputs[name]
            editor = self._editor(name, pin.dtype, parameters.get(name, pin.value))
            self._form.addRow(QLabel(name), editor)
            self._editors[name] = (editor, pin.dtype)

        pick_button = QPushButton("Pick pixel…")
        pick_button.setToolTip(
            "Grab a full-screen frame, click a pixel, and fill X, Y, COLOR from it"
        )
        pick_button.clicked.connect(self._pick_pixel)
        self._form.addRow(pick_button)

    def _build_region_compare_rows(
        self, template: Any, parameters: dict[str, Any]
    ) -> None:
        """Properties rows for a REGION COMPARE block (issue #18).

        REGION + MODE combobox (diff/shape/template); REFERENCE is shown
        only in template mode; TOLERANCE uses the standard float editor.
        """
        assert self._block is not None

        mode_combo = QComboBox()
        mode_combo.addItems(REGION_COMPARE_MODES)
        mode_combo.setCurrentText(
            str(parameters.get("MODE") or template.inputs["MODE"].value or "diff")
        )
        mode_combo.setToolTip(PIN_DESCRIPTIONS.get("MODE", ""))

        region_edit = QLineEdit(str(parameters.get("REGION") or ""))
        region_edit.setToolTip(PIN_DESCRIPTIONS["REGION"])

        reference_edit = QLineEdit(str(parameters.get("REFERENCE") or ""))
        reference_edit.setToolTip(PIN_DESCRIPTIONS["REFERENCE"])
        reference_row = QWidget()
        reference_layout = QHBoxLayout(reference_row)
        reference_layout.setContentsMargins(0, 0, 0, 0)
        reference_layout.addWidget(reference_edit, 1)

        def on_mode_changed(text: str) -> None:
            self._set_value("MODE", text)
            self._set_reference_visibility(text == "template")

        mode_combo.currentTextChanged.connect(on_mode_changed)
        region_edit.textChanged.connect(partial(self._set_value, "REGION"))
        reference_edit.textChanged.connect(partial(self._set_value, "REFERENCE"))

        self._mode_combo = mode_combo
        self._region_edit = region_edit
        self._reference_row = reference_row
        self._reference_edit = reference_edit

        self._form.addRow(QLabel("MODE"), mode_combo)
        self._form.addRow(QLabel("REGION"), region_edit)
        self._form.addRow(QLabel("REFERENCE"), reference_row)

        pin = template.inputs["TOLERANCE"]
        editor = self._editor("TOLERANCE", pin.dtype, parameters.get("TOLERANCE", pin.value))
        self._form.addRow(QLabel("TOLERANCE"), editor)
        self._editors["TOLERANCE"] = (editor, pin.dtype)

        self._set_reference_visibility(mode_combo.currentText() == "template")

    def _pick_pixel(self) -> None:
        """Open the full-screen pixel picker and write X/Y/COLOR to the block."""
        assert self._block is not None
        dialog = PixelPickerDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.pixel()
        if result is None:
            return
        x, y, b, g, r = result
        self._set_value("X", x)
        self._set_value("Y", y)
        self._set_value("COLOR", f"{b},{g},{r}")

    def _pick_region(self) -> None:
        """Open the full-screen region picker and write the result to REGION."""
        assert self._block is not None and self._region_edit is not None
        dialog = RegionPickerDialog(parent=self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        rect = dialog.region()
        if rect is None:
            return
        spec = f"{rect.x()},{rect.y()},{rect.width()},{rect.height()}"
        self._region_edit.setText(spec)
        self._set_value("REGION", spec)

    @staticmethod
    def _attach_code_completer(editor: QLineEdit) -> None:
        """Suggest evdev code names (``KEY_A``, ``BTN_LEFT``, …) while typing."""
        completer = QCompleter(code_names(), editor)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        editor.setCompleter(completer)

    def _build_device_row(self, parameters: dict[str, Any], *, is_output: bool = False) -> None:
        assert self._block is not None
        combo = QComboBox()
        combo.setEditable(True)
        if is_output:
            self._populate_output_devices(combo)
            combo.setToolTip(
                "Virtual output device name (created lazily by the OUTPUT block)."
            )
            refresh_tooltip = "Virtual output devices are created by name; nothing to rescan"
        else:
            self._populate_devices(combo)
            combo.setToolTip(
                "evdev input device to read (e.g. /dev/input/event0)."
            )
            refresh_tooltip = "Re-scan /dev/input for available devices"

        def device_changed(index: int) -> None:
            block = self._block
            if block is None:
                return
            data = combo.itemData(index)
            path = data if isinstance(data, str) else combo.currentText()
            block.parameters["DEVICE"] = path
            self.parametersChanged.emit()

        combo.currentIndexChanged.connect(device_changed)

        current = str(parameters.get("DEVICE") or "")
        match = next(
            (
                index
                for index in range(combo.count())
                if combo.itemData(index) == current
            ),
            None,
        )
        if match is not None:
            combo.setCurrentIndex(match)
        elif current:
            combo.setEditText(current)

        def refresh_devices() -> None:
            if is_output:
                self._populate_output_devices(combo)
            else:
                self._populate_devices(combo)

        refresh = QPushButton("Refresh")
        refresh.setToolTip(refresh_tooltip)
        refresh.clicked.connect(refresh_devices)

        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(combo, 1)
        layout.addWidget(refresh)
        self._device_combo = combo
        self._form.addRow(QLabel("Device"), row)

    def _populate_output_devices(self, combo: QComboBox) -> None:
        """Fill the output device combo with suggested virtual device names.

        Virtual uinput devices are created lazily by name (there is nothing to
        discover under /dev/input), so the presets double as the pickable
        targets and the combo stays editable for a free-form device name.
        """
        combo.blockSignals(True)
        combo.clear()
        for name in OUTPUT_DEVICE_PRESETS:
            combo.addItem(name, name)
        combo.blockSignals(False)

    def _populate_devices(self, combo: QComboBox) -> None:
        combo.blockSignals(True)
        combo.clear()
        try:
            devices = list_devices()
        except OSError:
            devices = []
        for info in devices:
            kinds = ", ".join(sorted(info.kinds))
            combo.addItem(f"{info.name} [{kinds}] ({info.path})", info.path)
        combo.blockSignals(False)

    def _build_record_row(self) -> None:
        assert self._block is not None
        button = QPushButton("Record key/button…")
        button.setToolTip(
            "Record a key press or button click from the selected input "
            "device and write its evdev code name (e.g. KEY_Q, BTN_LEFT) "
            "into the CODE field"
        )
        status = QLabel("")
        # Let the active palette supply the text color so the status label
        # follows the light/dark theme instead of a hardcoded hex color
        # (issue #20 acceptance: no hardcoded hex in GUI painting code).
        status.setStyleSheet("font-size: 11px;")
        self._record_button = button
        self._record_status = status

        def start_recording() -> None:
            block = self._block
            if block is None:
                return
            path = str(block.parameters.get("DEVICE") or "")
            self._recorder.start([path] if path else None)
            button.setEnabled(False)
            status.setText("recording… press a key or button on the device")

        def on_recorded(code_name: str) -> None:
            # The recorder outlives the record row: a queued ``recorded``
            # signal may arrive after _rebuild() deleted these widgets. Ignore
            # events from any build other than the current one (`is` on a
            # deleted PySide wrapper compares Python identity only, so it is
            # safe even once the C++ object is gone).
            if self._record_button is not button:
                return
            button.setEnabled(True)
            status.setText(f"recorded {code_name}")
            editor = self._editors.get("CODE")
            if editor is not None:
                edit_widget = editor[0]
                if isinstance(edit_widget, QLineEdit):
                    edit_widget.setText(code_name)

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
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(button)
        layout.addWidget(status, 1)
        self._form.addRow(QLabel("Record"), row)

    def _editor(
        self, name: str, dtype: PinDType, value: bool | int | float | str | None
    ) -> QWidget:
        if dtype is PinDType.BOOL:
            checkbox = QCheckBox()
            checkbox.setChecked(bool(value))
            checkbox.setToolTip(f"Set the boolean value of input pin {name}")
            checkbox.toggled.connect(partial(self._set_value, name))
            return checkbox
        description = PIN_DESCRIPTIONS.get(name, f"Input pin {name} ({dtype.value}).")
        if dtype is PinDType.INT:
            spinbox = QSpinBox()
            spinbox.setRange(-2_147_483_648, 2_147_483_647)
            spinbox.setValue(int(value if isinstance(value, int) else 0))
            spinbox.setToolTip(f"{name} (int) — {description}")
            spinbox.valueChanged.connect(partial(self._set_value, name))
            return spinbox
        if dtype is PinDType.FLOAT:
            float_spin = QDoubleSpinBox()
            float_spin.setRange(-1e9, 1e9)
            float_spin.setValue(float(value if isinstance(value, (int, float)) else 0.0))
            float_spin.setToolTip(f"{name} (float) — {description}")
            float_spin.valueChanged.connect(partial(self._set_value, name))
            return float_spin
        line_edit = QLineEdit(str(value if value is not None else ""))
        line_edit.setToolTip(f"{name} (string) — {description}")
        line_edit.textChanged.connect(partial(self._set_value, name))
        return line_edit

    def _set_value(self, name: str, value: bool | int | float | str) -> None:
        if self._block is None:
            return
        self._block.parameters[name] = value
        self.parametersChanged.emit()
