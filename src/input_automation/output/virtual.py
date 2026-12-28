"""Virtual output device: injects mouse/keyboard events via uinput.

Games and applications receive these as real hardware input. Headless-testable:
pass a fake ``backend`` implementing the small ``UinputBackend`` protocol.

Permissions: /dev/uinput must be writable (see install/system-setup.sh).
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

from evdev import ecodes

from input_automation.devices.discovery import OWN_VENDOR_ID
from input_automation.devices.keys import name_for

logger = logging.getLogger(__name__)

__all__ = ["VirtualDevice", "create_uinput_device", "uinput_available"]

UINPUT_PATH = Path("/dev/uinput")
UINPUT_MODULE_NAME = "input-automation-virtual"

SETTLE_S = 0.5

ButtonType = str  # "left" | "right" | "middle"


class UinputBackend(Protocol):
    """Surface of uinput.Device that VirtualDevice needs."""

    def emit(self, event: tuple[int, int], value: int, syn: bool = True) -> None: ...


class RecordingBackend:
    """Records every emit() instead of sending events to the kernel.

    Used for ``--dry-run`` and tests; also handy to inspect what a macro
    would send without touching real input.
    """

    def __init__(self) -> None:
        self.events: list[tuple[tuple[int, int], int, bool]] = []

    def emit(self, event: tuple[int, int], value: int, syn: bool = True) -> None:
        self.events.append((event, value, syn))

    def describe(self) -> str:
        return " ".join(
            f"{name_for(etype, code)}={value}" for (etype, code), value, _syn in self.events
        )


def _default_event_specs() -> list[tuple[int, int]]:
    """Event set for the virtual device: standard keys + mouse axes/buttons."""
    specs: list[tuple[int, int]] = [
        (ecodes.EV_KEY, code) for code in range(1, 249)  # KEY_ESC..KEY_MICMUTE band
    ]
    specs += [
        (ecodes.EV_REL, ecodes.REL_X),
        (ecodes.EV_REL, ecodes.REL_Y),
        (ecodes.EV_REL, ecodes.REL_WHEEL),
        (ecodes.EV_REL, ecodes.REL_HWHEEL),
        (ecodes.EV_KEY, ecodes.BTN_LEFT),
        (ecodes.EV_KEY, ecodes.BTN_RIGHT),
        (ecodes.EV_KEY, ecodes.BTN_MIDDLE),
    ]
    return specs


def create_uinput_device(specs: Sequence[tuple[int, ...]], name: str) -> UinputBackend:
    """Create a real uinput device that is recognizable as ours.

    The desktop needs a moment to pick a new device up and silently ignores
    what is sent before that; callers have to allow for :data:`SETTLE_S`.
    """
    import uinput as uinput_module

    device = uinput_module.Device(
        specs, name=name, bustype=ecodes.BUS_VIRTUAL, vendor=OWN_VENDOR_ID
    )
    return cast(UinputBackend, device)


def uinput_available() -> tuple[bool, str]:
    """Check that /dev/uinput is writable; return (ok, hint)."""
    if not UINPUT_PATH.exists():
        return False, (
            f"{UINPUT_PATH} does not exist — load the kernel module: sudo modprobe uinput"
        )
    if not os.access(UINPUT_PATH, os.W_OK):
        return False, (
            f"no write permission on {UINPUT_PATH}. Install the udev rule "
            "(install/system-setup.sh) or add your user to the 'input' group, then relogin."
        )
    return True, ""


class VirtualDevice:
    """Emit mouse/keyboard events through a virtual uinput device."""

    def __init__(
        self,
        backend: UinputBackend | None = None,
        *,
        name: str = UINPUT_MODULE_NAME,
    ) -> None:
        if backend is None:
            backend = create_uinput_device(_default_event_specs(), name)
            time.sleep(SETTLE_S)
        self._backend = backend
        self._closed = False

    # -- context manager ----------------------------------------------------

    def __enter__(self) -> VirtualDevice:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        destroy = getattr(self._backend, "destroy", None)
        if callable(destroy):
            destroy()

    # -- keyboard -----------------------------------------------------------

    def key_press(self, code: int) -> None:
        self._check_closed()
        self._backend.emit((ecodes.EV_KEY, code), 1)

    def key_release(self, code: int) -> None:
        self._check_closed()
        self._backend.emit((ecodes.EV_KEY, code), 0)

    def key_tap(self, code: int, times: int = 1, delay_ms: int = 10) -> None:
        """Press and release ``code`` ``times`` times."""
        for i in range(times):
            self.key_press(code)
            time.sleep(delay_ms / 1000)
            self.key_release(code)
            if i < times - 1:
                time.sleep(delay_ms / 1000)

    # -- mouse --------------------------------------------------------------

    def mouse_move(self, dx: int, dy: int) -> None:
        """Move the cursor by a relative offset."""
        self._check_closed()
        if dx:
            # Without a final SYN the movement would stay queued.
            self._backend.emit((ecodes.EV_REL, ecodes.REL_X), dx, syn=not dy)
        if dy:
            self._backend.emit((ecodes.EV_REL, ecodes.REL_Y), dy)

    def mouse_click(self, button: ButtonType = "left", times: int = 1) -> None:
        codes = {
            "left": ecodes.BTN_LEFT,
            "right": ecodes.BTN_RIGHT,
            "middle": ecodes.BTN_MIDDLE,
        }
        if button not in codes:
            raise ValueError(f"unknown mouse button {button!r}")
        self._check_closed()
        code = codes[button]
        for _ in range(times):
            self._backend.emit((ecodes.EV_KEY, code), 1)
            time.sleep(0.01)
            self._backend.emit((ecodes.EV_KEY, code), 0)
            if times > 1:
                time.sleep(0.05)

    def scroll(self, dy: int) -> None:
        """Scroll vertically; positive dy scrolls up."""
        self._check_closed()
        self._backend.emit((ecodes.EV_REL, ecodes.REL_WHEEL), dy)

    # -- helpers ------------------------------------------------------------

    def _check_closed(self) -> None:
        if self._closed:
            raise RuntimeError("virtual device is closed")
