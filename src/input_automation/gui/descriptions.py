"""Texts for tooltips on palette items, blocks and property editors."""

from __future__ import annotations

# Human-readable descriptions used for tooltips on palette items and block
# items. Keys match the engine registry type names.
BLOCK_DESCRIPTIONS: dict[str, str] = {
    "AND": "Output Q is true when both inputs IN1 and IN2 are true.",
    "OR": "Output Q is true when at least one input IN1/IN2 is true.",
    "XOR": "Output Q is true when exactly one input is true.",
    "NOT": "Output Q is the inverse of input IN.",
    "SR": "SET/RESET flip-flop: S sets Q, R resets Q (reset priority).",
    "TOGGLE": "T flip-flop: Q toggles on each rising edge of IN (one-button on/off latching).",
    "TON": "On-delay timer: Q turns true once elapsed >= PT while IN stays true.",
    "TOF": "Off-delay timer: Q stays true while IN is true and for PT after IN goes false.",
    "TP": "Pulse timer: Q true for PT after each IN rising edge.",
    "CTU": "Up counter: CV increments on CU rising edges; Q true while CV >= PV.",
    "CLK": "Periodic clock: Q true for ON seconds every PERIOD cycle (DT-driven).",
    "EQ": "Output Q true when IN1 == IN2 (numeric comparison).",
    "NE": "Output Q true when IN1 != IN2 (numeric comparison).",
    "LT": "Output Q true when IN1 < IN2 (numeric comparison).",
    "GT": "Output Q true when IN1 > IN2 (numeric comparison).",
    "THRESHOLD": "Output Q true when IN >= LIMIT (threshold crossed).",
    "PASS": "Pass-through buffer: output Q follows input IN unchanged.",
    "MUX": "2:1 multiplexer: Q = IN2 while SEL is true, otherwise IN1.",
    "INPUT": "Reads an evdev device: Q true when CODE is pressed; VALUE holds the code.",
    "OUTPUT": "Writes to a uinput device: presses CODE when Q is true.",
    "CAPTURE": "Screen region analysis: VALUE/Q reflect pixels matching COLOR within TOLERANCE.",
    "PIXEL_COLOR": "Samples one pixel; Q true when its color matches COLOR within TOLERANCE.",
    "REGION_COMPARE": "Region-level trigger: Q true when a frame comparison exceeds TOLERANCE.",
}

# Short descriptions for the configurable (defaulted) input pins shown in the
# properties panel. Unknown pins fall back to a generic message.
PIN_DESCRIPTIONS: dict[str, str] = {
    "PT": "Preset time in seconds (on-delay / off-delay / pulse timer).",
    "DT": "Seconds since the last scan cycle.",
    "PV": "Preset value (target count).",
    "ON": "Seconds Q is true within each clock cycle.",
    "PERIOD": "Clock cycle time in seconds.",
    "TOLERANCE": "Per-channel color tolerance, 0..255.",
    "LIMIT": "Threshold limit value.",
    "CODE": "evdev code name, e.g. KEY_Q or BTN_LEFT.",
    "REGION": "Screen region to capture, e.g. '0,0,1920,1080'.",
    "MODE": "Capture mode: 'color' or 'threshold'.",
    "COLOR": "Target BGR color 'b,g,r' (color mode).",
    "VALUE": "Value written to / read from the device (INT).",
    "UNIT": "'pixels' = absolute frame pixels; 'percent' = 0..100 of frame width/height.",
    "TEMPLATE": "Filesystem path to a template image (PNG/JPG) for template mode.",
    "X": "Pixel X coordinate on the captured frame.",
    "Y": "Pixel Y coordinate on the captured frame.",
    "REFERENCE": "Reference image path (PNG/JPG) for REGION COMPARE template mode.",
}
