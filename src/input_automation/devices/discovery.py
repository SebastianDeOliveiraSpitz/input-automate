"""Enumerate input devices under /dev/input via evdev.

Headless-testable: everything that touches the filesystem or evdev goes
through small injectable seams (``open_device``, the directory listing).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from evdev import InputDevice, ecodes

__all__ = ["DeviceInfo", "DeviceKind", "device_paths", "is_own_device", "list_devices"]

INPUT_DIR = Path("/dev/input")

# Vendor id of the virtual devices we create ("IA"). They are recognized by it
# and not read back, or a project could trigger itself with the keys it sends.
OWN_VENDOR_ID = 0x4941


class DeviceKind:
    """Classification labels for input devices."""

    KEYBOARD = "keyboard"
    MOUSE = "mouse"
    TOUCHPAD = "touchpad"
    GAMEPAD = "gamepad"
    OTHER = "other"


@dataclass(frozen=True)
class DeviceInfo:
    """Facts about one input device, safe to serialize."""

    path: str
    name: str
    phys: str
    kinds: frozenset[str]

    def as_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "name": self.name,
            "phys": self.phys,
            "kinds": sorted(self.kinds),
        }


class DeviceLike(Protocol):
    """The surface of evdev.InputDevice that discovery needs."""

    name: str
    phys: str

    def capabilities(self, verbose: bool = False) -> dict[int, list[int]]: ...

    def close(self) -> None: ...


_GAMEPAD_BUTTONS = frozenset(range(ecodes.BTN_SOUTH, ecodes.BTN_THUMBR + 1))


def classify_device(caps: dict[int, list[int]]) -> frozenset[str]:
    """Map evdev capabilities to device kinds."""
    keys = set(caps.get(ecodes.EV_KEY, []))
    has_rel = ecodes.EV_REL in caps
    has_abs = ecodes.EV_ABS in caps
    kinds: set[str] = set()

    # Power buttons, headsets and mice also have some KEY_* codes.
    if ecodes.KEY_A in keys:
        kinds.add(DeviceKind.KEYBOARD)
    mouse_buttons = {ecodes.BTN_LEFT, ecodes.BTN_RIGHT, ecodes.BTN_MIDDLE}
    if has_rel and keys & mouse_buttons:
        kinds.add(DeviceKind.MOUSE)
    if has_abs and ecodes.BTN_TOUCH in keys:
        kinds.add(DeviceKind.TOUCHPAD)
    if keys & _GAMEPAD_BUTTONS:
        kinds.add(DeviceKind.GAMEPAD)
    if not kinds:
        kinds.add(DeviceKind.OTHER)
    return frozenset(kinds)


def device_info(path: Path, device: DeviceLike) -> DeviceInfo:
    caps = {code: list(vals) for code, vals in device.capabilities().items()}
    return DeviceInfo(
        path=str(path),
        name=device.name or "<unnamed>",
        phys=device.phys or "",
        kinds=classify_device(caps),
    )


def open_device(path: Path) -> DeviceLike:
    # cast: InputDevice.capabilities() has overloads the Protocol narrows to
    # the no-arg call we make; runtime shape is identical.
    return cast(DeviceLike, InputDevice(str(path)))


DeviceOpener = Callable[[Path], DeviceLike]
ErrorCallback = Callable[[Path, Exception], None]


def device_paths(directory: Path = INPUT_DIR) -> list[Path]:
    """Event device nodes in numeric order (event2 before event10)."""
    return sorted(directory.glob("event*"), key=lambda path: (len(path.name), path.name))


def is_own_device(device: object) -> bool:
    """Whether ``device`` is one of the virtual devices this program created."""
    return getattr(getattr(device, "info", None), "vendor", None) == OWN_VENDOR_ID


def list_devices(
    directory: Path = INPUT_DIR,
    open_device_fn: DeviceOpener | None = None,
    on_error: ErrorCallback | None = None,
) -> list[DeviceInfo]:
    """List the evdev devices in ``directory``, without unreadable ones and our own.

    ``on_error`` (if given) is called for every path that could not be opened,
    e.g. to warn about missing ``input`` group permissions.
    """
    opener = open_device_fn if open_device_fn is not None else open_device
    infos: list[DeviceInfo] = []
    for path in device_paths(directory):
        try:
            device = opener(path)
        except OSError as exc:
            if on_error is not None:
                on_error(path, exc)
            continue
        try:
            if not is_own_device(device):
                infos.append(device_info(path, device))
        except OSError as exc:  # unplugged while we were looking at it
            if on_error is not None:
                on_error(path, exc)
        finally:
            device.close()
    return infos
