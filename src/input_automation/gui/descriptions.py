"""Names and explanations of blocks and pins, as shown in the editor."""

from __future__ import annotations

import re
from dataclasses import dataclass

# What a block does, by its type name in the engine registry.
BLOCK_DESCRIPTIONS: dict[str, str] = {
    "AND": "On while both inputs are on.",
    "OR": "On while at least one input is on.",
    "XOR": "On while exactly one of the inputs is on.",
    "NOT": "On while the input is off, and the other way round.",
    "SR": "Set switches the output on, Reset switches it off. Reset wins.",
    "TOGGLE": "Every press of the input switches the output on or off.",
    "TON": "Switches on once the input has been on for the given time.",
    "TOF": "Stays on for the given time after the input went off.",
    "TP": "Every press of the input gives one pulse of the given length.",
    "CTU": "Counts how often the input goes on. The output is on from the target count.",
    "CLK": "Switches on and off periodically while enabled.",
    "EQ": "On while both numbers are equal.",
    "NE": "On while the numbers differ.",
    "LT": "On while input 1 is less than input 2.",
    "GT": "On while input 1 is greater than input 2.",
    "THRESHOLD": "On while the input is at least as large as the limit.",
    "PASS": "Passes a number on unchanged.",
    "MUX": "Passes on input 1, or input 2 while “Use input 2” is on.",
    "INPUT": "On while a key or button of a keyboard, mouse or gamepad is pressed.",
    "OUTPUT": "Holds a key or button of a virtual keyboard or mouse down.",
    "CAPTURE": "Measures a part of the screen, for example how much of it has a color.",
    "PIXEL_COLOR": "On while a pixel on the screen has the given color.",
    "REGION_COMPARE": "Notices changes in a part of the screen, or compares it with an image.",
}

# Explanations of settings; other pins fall back to a generic message.
PIN_DESCRIPTIONS: dict[str, str] = {
    "PT": "Time in seconds.",
    "DT": "Seconds per scan cycle; leave at 0 to follow the real clock.",
    "PV": "The output switches on from this count.",
    "ON": "How many seconds the output is on in each period.",
    "PERIOD": "Seconds from one start to the next.",
    "TOLERANCE": "How far each color channel may differ (0 to 255). For Compare Region: "
    "the result (0 to 1) from which the output is on.",
    "LIMIT": "The output is on from this value.",
    "CODE": "Linux name of the key or button, e.g. KEY_Q or BTN_LEFT.",
    "REGION": "Part of the screen as x,y,width,height, e.g. '0,0,1920,1080'; "
    "empty = whole screen.",
    "MODE": (
        "color: share of matching pixels; bar: fill level; threshold: brightness; "
        "template: best match of an image; diff/shape: comparison with the last frame."
    ),
    "COLOR": "Color as blue,green,red, each 0 to 255.",
    "VALUE": "Position (0 to 255) or movement per cycle of an axis; leave at 1 for keys.",
    "UNIT": "Whether the region is given in pixels or in percent of the screen.",
    "TEMPLATE": "Image (PNG or JPG) to look for in template mode.",
    "X": "Pixels from the left edge of the screen.",
    "Y": "Pixels from the top edge of the screen.",
    "REFERENCE": "Image (PNG or JPG) to compare with in template mode.",
}


# -- readable names --------------------------------------------------------
# Project files and the engine use the terse PLC names. The editor shows these.


@dataclass(frozen=True)
class BlockStyle:
    """How the editor presents a block type."""

    title: str
    group: str


# Groups in the order of the palette, with the hue of their icons.
BLOCK_GROUPS: dict[str, str] = {
    "Inputs": "blue",
    "Outputs": "orange",
    "Logic": "purple",
    "Compare": "green",
    "Time and Counting": "yellow",
    "Signals": "teal",
}

_BLOCK_STYLES: dict[str, BlockStyle] = {
    "INPUT": BlockStyle("Key or Button", "Inputs"),
    "CAPTURE": BlockStyle("Screen Region", "Inputs"),
    "PIXEL_COLOR": BlockStyle("Pixel Color", "Inputs"),
    "REGION_COMPARE": BlockStyle("Compare Region", "Inputs"),
    "OUTPUT": BlockStyle("Press Key", "Outputs"),
    "AND": BlockStyle("And", "Logic"),
    "OR": BlockStyle("Or", "Logic"),
    "XOR": BlockStyle("Either Or", "Logic"),
    "NOT": BlockStyle("Not", "Logic"),
    "SR": BlockStyle("Set and Reset", "Logic"),
    "TOGGLE": BlockStyle("Toggle", "Logic"),
    "EQ": BlockStyle("Equal", "Compare"),
    "NE": BlockStyle("Not Equal", "Compare"),
    "GT": BlockStyle("Greater Than", "Compare"),
    "LT": BlockStyle("Less Than", "Compare"),
    "THRESHOLD": BlockStyle("At Least", "Compare"),
    "TON": BlockStyle("On Delay", "Time and Counting"),
    "TOF": BlockStyle("Off Delay", "Time and Counting"),
    "TP": BlockStyle("Pulse", "Time and Counting"),
    "CLK": BlockStyle("Clock", "Time and Counting"),
    "CTU": BlockStyle("Counter", "Time and Counting"),
    "MUX": BlockStyle("Select Value", "Signals"),
    "PASS": BlockStyle("Pass Through", "Signals"),
}


def block_style(type_name: str) -> BlockStyle:
    """Title and group of a block type, also for types added later."""
    fallback = BlockStyle(type_name.replace("_", " ").title(), "Signals")
    return _BLOCK_STYLES.get(type_name, fallback)


def block_order(type_name: str) -> int:
    """Position within the palette group: as listed above, unknown types last."""
    order = list(_BLOCK_STYLES)
    return order.index(type_name) if type_name in _BLOCK_STYLES else len(order)


def block_name(type_name: str, block_id: str) -> str:
    """What to call a block: ``TON1`` is "On Delay 1", ``my_timer`` is "my timer"."""
    number = block_id.removeprefix(type_name)
    if number != block_id and number.isdigit():
        return f"{block_style(type_name).title} {number}"
    return block_id.replace("_", " ")


_PIN_TITLES: dict[str, str] = {
    "IN": "Input",
    "IN1": "Input 1",
    "IN2": "Input 2",
    "Q": "Output",
    "S": "Set",
    "R": "Reset",
    "PT": "Time",
    "ET": "Elapsed",
    "DT": "Cycle time (0 = automatic)",
    "CU": "Count",
    "PV": "Target",
    "CV": "Total",
    "SEL": "Use input 2",
    "ON": "On time",
    "CODE": "Key",
    "UNIT": "Region unit",
}

_SPECIAL_PIN_TITLES: dict[tuple[str, str], str] = {
    ("OUTPUT", "Q"): "Press",
    ("INPUT", "Q"): "Pressed",
    ("CLK", "IN"): "Enable",
    ("REGION_COMPARE", "TOLERANCE"): "Limit",
}


def pin_title(type_name: str, pin_name: str) -> str:
    """Readable name of a pin."""
    special = _SPECIAL_PIN_TITLES.get((type_name, pin_name))
    return special or _PIN_TITLES.get(pin_name) or pin_name.capitalize()


# Kernel names such as VOLUMEDOWN and LEFTCTRL are several words in one.
_KEY_PREFIX = re.compile(r"^(LEFT|RIGHT|VOLUME|PAGE|NEXT|PREVIOUS|PLAY|BRIGHTNESS)(?=[A-Z])")

_SECONDS = {"PT", "ET", "DT", "PERIOD", "ON"}


def format_value(pin_name: str, value: object) -> str:
    """A pin's value the way people write it: ``0.5 s``, ``F10``."""
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float):
        number = f"{round(value, 2 if pin_name == 'ET' else 4):.6g}"
        return f"{number} s" if pin_name in _SECONDS else number
    text = str(value)
    if pin_name == "CODE":
        kind, separator, name = text.partition("_")
        if separator and kind == "KEY":
            name = _KEY_PREFIX.sub(r"\1 ", name)
            return name if len(name) <= 3 else name.replace("_", " ").capitalize()
        if separator and kind == "BTN":
            return f"{name.replace('_', ' ').capitalize()} button"
    if pin_name in ("DEVICE", "TEMPLATE", "REFERENCE"):
        return text.rpartition("/")[2]
    return text
