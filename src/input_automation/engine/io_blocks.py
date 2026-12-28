"""Device input/output blocks for the scan engine (T7/T8/T9).

These blocks declare the pin interface between physical devices / screen
capture and the pure-Python engine. The engine layer stays IO-free: blocks
never open devices themselves. IO read providers write input-block output
pins before each cycle; IO write providers read output-block input pins after
each cycle and drive the outside world; :meth:`Block.evaluate` is a
pass-through so wired values are current.
"""

from __future__ import annotations

from input_automation.engine.block import Block
from input_automation.engine.pins import Pin
from input_automation.engine.registry import default_registry
from input_automation.project.pins import PinDirection, PinDType

__all__ = ["InputBlock", "OutputBlock"]


class InputBlock(Block):
    """Reads evdev device state into output pins (T7).

    Pins:

    - ``DEVICE`` (string, in) -- device name, device path such as
      ``"/dev/input/event0"``, or empty for any device
    - ``CODE`` (string, in) -- evdev code name, e.g. ``"KEY_Q"``, ``"BTN_LEFT"``,
      ``"ABS_X"`` (resolved by :func:`input_automation.io.evdev.resolve_evdev_code`)
    - ``Q`` (bool, out) -- true while the key/button is down, or while the
      axis value is nonzero
    - ``VALUE`` (int, out) -- 1/0 for keys and buttons, the position of
      absolute axes, the movement since the last cycle for relative axes

    The block never touches evdev. An IO provider writes ``Q`` and ``VALUE``
    before each cycle; :meth:`evaluate` is a pass-through.
    """

    type_name = "INPUT"
    category = "Input"
    input_pins = (
        Pin("DEVICE", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("CODE", PinDirection.INPUT, PinDType.STRING, default=""),
    )
    output_pins = (
        Pin("Q", PinDirection.OUTPUT, PinDType.BOOL),
        Pin("VALUE", PinDirection.OUTPUT, PinDType.INT, default=0),
    )

    def evaluate(self) -> None:
        """Pass-through: output pins hold the state the IO provider wrote."""


class OutputBlock(Block):
    """Write a pin state to a virtual uinput device (T8).

    Pins:

    - ``DEVICE`` (string, in) -- virtual uinput device name; empty for the
      default ``"virtual-keyboard"``
    - ``CODE`` (string, in) -- evdev code name, e.g. ``"KEY_Q"``,
      ``"BTN_LEFT"``, ``"ABS_X"`` (resolved by
      :func:`input_automation.io.evdev.resolve_evdev_code`)
    - ``Q`` (bool, in) -- state to write: true asserts, false deasserts
    - ``VALUE`` (int, in) -- position of absolute axes (0..255) while Q is
      true, or movement per cycle for relative axes such as ``"REL_WHEEL"``;
      leave it at 1 for keys and buttons

    The block never touches uinput. An IO write provider
    (:class:`input_automation.io.uinput.UinputOutputProvider`) reads ``Q``
    and ``VALUE`` after each cycle and injects the event;
    :meth:`evaluate` is a pass-through so values wired from predecessors
    are current.
    """

    type_name = "OUTPUT"
    category = "Output"
    input_pins = (
        Pin("DEVICE", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("CODE", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("Q", PinDirection.INPUT, PinDType.BOOL, default=False),
        Pin("VALUE", PinDirection.INPUT, PinDType.INT, default=1),
    )
    output_pins = ()

    def evaluate(self) -> None:
        """Pass-through: nothing to compute; the provider drives the device."""


class CaptureBlock(Block):
    """Measure a captured screen region each cycle (T9).

    Pins:
    - ``REGION`` (string, in) -- ``"x,y,w,h"`` rectangle of the captured frame
      to measure; empty = whole frame
    - ``MODE`` (string, in) -- measurement mode: ``"color"`` (default),
      ``"threshold"``, ``"template"``, or ``"bar"``
    - ``COLOR`` (string, in) -- target BGR color ``"b,g,r"`` (color/bar mode)
    - ``TOLERANCE`` (int, in) -- per-channel tolerance around ``COLOR`` (0..255)
    - ``LIMIT`` (float, in) -- ``Q`` is true while ``VALUE >= LIMIT``
    - ``UNIT`` (string, in) -- ``"pixels"`` (default): ``REGION`` is absolute
      frame pixels; ``"percent"``: ``REGION`` is 0..100 percent of the frame
      width/height, converted to pixels at capture time
    - ``TEMPLATE`` (string, in) -- filesystem path to a template image
      (PNG/JPG); only used by ``"template"`` mode

    Outputs:
    - ``VALUE`` (float, out) -- measured fraction in ``[0, 1]``
    - ``Q`` (bool, out) -- ``VALUE >= LIMIT``

    The block never touches the screen.
    :class:`input_automation.io.capture.CaptureInputProvider` grabs a frame
    and writes ``VALUE``/``Q`` before each cycle; :meth:`evaluate` is a
    pass-through so values wired from predecessors are current.
    """

    type_name = "CAPTURE"
    category = "Input"
    input_pins = (
        Pin("REGION", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("MODE", PinDirection.INPUT, PinDType.STRING, default="color"),
        Pin("COLOR", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("TOLERANCE", PinDirection.INPUT, PinDType.INT, default=40),
        Pin("LIMIT", PinDirection.INPUT, PinDType.FLOAT, default=0.5),
        Pin("UNIT", PinDirection.INPUT, PinDType.STRING, default="pixels"),
        Pin("TEMPLATE", PinDirection.INPUT, PinDType.STRING, default=""),
    )
    output_pins = (
        Pin("VALUE", PinDirection.OUTPUT, PinDType.FLOAT),
        Pin("Q", PinDirection.OUTPUT, PinDType.BOOL),
    )

    def evaluate(self) -> None:
        """Pass-through: nothing to compute; the provider drives the pins."""


class PixelColorBlock(Block):
    """Sample one screen pixel each cycle and compare it to a target color (issue #18).

    Pins:
    - ``X`` (int, in) -- pixel X coordinate, default 0
    - ``Y`` (int, in) -- pixel Y coordinate, default 0
    - ``COLOR`` (string, in) -- target BGR color ``"b,g,r"``, default ``"0,0,0"``
    - ``TOLERANCE`` (int, in) -- per-channel tolerance around ``COLOR`` (0..255), default 40

    Outputs:
    - ``VALUE`` (int, out) -- ``1`` when the pixel matches, ``0`` otherwise
    - ``Q`` (bool, out) -- ``VALUE == 1``

    The block never touches the screen.
    :class:`input_automation.io.capture.CaptureInputProvider` grabs a frame and
    writes ``VALUE``/``Q`` before each cycle; :meth:`evaluate` is a
    pass-through so values wired from predecessors are current.
    """

    type_name = "PIXEL_COLOR"
    category = "Input"
    input_pins = (
        Pin("X", PinDirection.INPUT, PinDType.INT, default=0),
        Pin("Y", PinDirection.INPUT, PinDType.INT, default=0),
        Pin("COLOR", PinDirection.INPUT, PinDType.STRING, default="0,0,0"),
        Pin("TOLERANCE", PinDirection.INPUT, PinDType.INT, default=40),
    )
    output_pins = (
        Pin("VALUE", PinDirection.OUTPUT, PinDType.INT, default=0),
        Pin("Q", PinDirection.OUTPUT, PinDType.BOOL, default=False),
    )

    def evaluate(self) -> None:
        """Pass-through: output pins hold the state the IO provider wrote."""


class RegionCompareBlock(Block):
    """Compare a screen region between two frames and report the difference (issue #18).

    Modes:
    - ``"diff"`` -- current region vs the previous frame's same region;
      VALUE is the fraction of changed pixels in ``[0, 1]``.
    - ``"shape"`` -- current region vs the previous frame's same region,
      ignoring colors (edge/structural similarity only);
      VALUE is a shape-similarity score in ``[0, 1]``.
    - ``"template"`` -- current region vs the reference image file given by
      ``REFERENCE``; VALUE is the template-match score in ``[0, 1]``.

    Pins:
    - ``REGION`` (string, in) -- ``"x,y,w,h"`` rectangle; empty = whole frame
    - ``MODE`` (string, in) -- ``"diff"`` | ``"shape"`` | ``"template"``, default ``"diff"``
    - ``REFERENCE`` (string, in) -- reference image path (template mode only), default ""
    - ``TOLERANCE`` (float, in) -- difference threshold 0.0..1.0, default 0.1

    Outputs:
    - ``VALUE`` (float, out) -- measured difference/similarity in ``[0, 1]``
    - ``Q`` (bool, out) -- ``VALUE >= TOLERANCE``

    The block never touches the screen.
    :class:`input_automation.io.capture.CaptureInputProvider` keeps the
    previous frame in memory and writes ``VALUE``/``Q`` before each cycle;
    :meth:`evaluate` is a pass-through so values wired from predecessors are current.
    """

    type_name = "REGION_COMPARE"
    category = "Input"
    input_pins = (
        Pin("REGION", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("MODE", PinDirection.INPUT, PinDType.STRING, default="diff"),
        Pin("REFERENCE", PinDirection.INPUT, PinDType.STRING, default=""),
        Pin("TOLERANCE", PinDirection.INPUT, PinDType.FLOAT, default=0.1),
    )
    output_pins = (
        Pin("VALUE", PinDirection.OUTPUT, PinDType.FLOAT, default=0.0),
        Pin("Q", PinDirection.OUTPUT, PinDType.BOOL, default=False),
    )

    def evaluate(self) -> None:
        """Pass-through: output pins hold the state the IO provider wrote."""


default_registry.register("INPUT", InputBlock)
default_registry.register("OUTPUT", OutputBlock)
default_registry.register("CAPTURE", CaptureBlock)
default_registry.register("PIXEL_COLOR", PixelColorBlock)
default_registry.register("REGION_COMPARE", RegionCompareBlock)
