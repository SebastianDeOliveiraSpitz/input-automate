"""Translate between evdev code names and numbers.

The kernel has several names for some codes (``BTN_LEFT``/``BTN_MOUSE``); evdev
then returns a tuple instead of a string. All lookups go through this module so
nobody else has to care.
"""

from __future__ import annotations

from typing import cast

from evdev import ecodes

__all__ = ["code_names", "name_for", "resolve_evdev_code"]

_PREFIXES = ("KEY_", "BTN_", "ABS_", "REL_")

# The common name where evdev lists another one first.
_PREFERRED = {
    getattr(ecodes, name): name
    for name in ("KEY_MUTE", "BTN_LEFT", "BTN_SOUTH", "BTN_EAST", "BTN_NORTH", "BTN_WEST")
}


def name_for(etype: int, code: int) -> str:
    """The usual name of a code, or ``code<N>`` if it has none."""
    names = cast("dict[int, dict[int, str | tuple[str, ...] | list[str]]]", ecodes.bytype)
    found = names.get(etype, {}).get(code)
    if found is None:
        return f"code{code}"
    if isinstance(found, str):
        return found
    return _PREFERRED.get(code, found[0]) if etype == ecodes.EV_KEY else found[0]


def resolve_evdev_code(name: object) -> int | None:
    """Resolve an evdev code name to its integer code.

    Accepts canonical names (``KEY_Q``, ``BTN_LEFT``, ``ABS_X``) and short
    key forms (``"q"`` -> ``KEY_Q``). Return ``None`` for anything unknown.
    """
    if not isinstance(name, str):
        return None
    if len(name) == 1 and name.isalnum():
        name = f"KEY_{name.upper()}"
    if not name.startswith(_PREFIXES):
        return None
    code = ecodes.ecodes.get(name)
    return code if isinstance(code, int) else None


def code_names() -> list[str]:
    """All key, button and axis names, sorted: suggestions for ``CODE`` pins."""
    return sorted(
        name
        for name, code in ecodes.ecodes.items()
        if isinstance(code, int)
        and name.startswith(_PREFIXES)
        and not name.endswith(("_MAX", "_CNT", "_MIN_INTERESTING"))
    )
