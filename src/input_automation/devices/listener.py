"""Real-time input event capture from evdev devices.

Normalized event model (``InputEvent``) plus a listener that watches any number
of devices from one background thread, including devices plugged in later.
"""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import selectors
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

from evdev import ecodes

from input_automation.devices.discovery import (
    INPUT_DIR,
    ErrorCallback,
    device_paths,
    is_own_device,
    open_device,
)
from input_automation.devices.keys import name_for

logger = logging.getLogger(__name__)

__all__ = ["DeviceListener", "InputEvent"]

_TYPE_NAMES = {
    ecodes.EV_KEY: "key",
    ecodes.EV_REL: "rel",
    ecodes.EV_ABS: "abs",
}

RESCAN_INTERVAL_S = 2.0

_KEY_ACTIONS = {0: "release", 1: "press", 2: "repeat"}
_REL_MOTION = {ecodes.REL_X, ecodes.REL_Y}
_REL_WHEEL = {
    ecodes.REL_WHEEL,
    ecodes.REL_HWHEEL,
    ecodes.REL_WHEEL_HI_RES,
    ecodes.REL_HWHEEL_HI_RES,
}


@dataclass(frozen=True)
class InputEvent:
    """One normalized input event, safe to display, queue or serialize."""

    ts: float
    path: str
    etype: str
    code: int
    code_name: str
    value: int
    action: str

    def as_dict(self) -> dict[str, object]:
        return {
            "ts": self.ts,
            "path": self.path,
            "type": self.etype,
            "code": self.code,
            "code_name": self.code_name,
            "value": self.value,
            "action": self.action,
        }

    def describe(self) -> str:
        stamp = time.strftime("%H:%M:%S", time.localtime(self.ts))
        stamp += f".{int(self.ts * 1000) % 1000:03d}"
        return f"{stamp}  {self.etype}:{self.code_name:<16} {self.action:<7} {self.path}"


class _RawEvent(Protocol):
    """The surface of evdev.InputEvent the listener needs."""

    type: int
    code: int
    value: int

    def timestamp(self) -> float: ...


class DeviceReader(Protocol):
    """The surface of evdev.InputDevice the listener needs."""

    name: str

    def fileno(self) -> int: ...

    def read(self) -> Iterable[_RawEvent]: ...

    def close(self) -> None: ...


ReaderOpener = Callable[[Path], DeviceReader]


def _action_for(etype: int, code: int, value: int) -> str:
    if etype == ecodes.EV_KEY:
        return _KEY_ACTIONS.get(value, f"value{value}")
    if etype == ecodes.EV_REL:
        if code in _REL_MOTION:
            return "motion"
        if code in _REL_WHEEL:
            return "wheel"
        return "rel"
    if etype == ecodes.EV_ABS:
        return "change"
    return "raw"


def _normalize(event: _RawEvent, path: str) -> InputEvent:
    return InputEvent(
        ts=event.timestamp(),
        path=path,
        etype=_TYPE_NAMES.get(event.type, f"type{event.type}"),
        code=event.code,
        code_name=name_for(event.type, event.code),
        value=event.value,
        action=_action_for(event.type, event.code, event.value),
    )


class DeviceListener:
    """Capture input events from one or more evdev devices.

    Consumers either pass a ``callback`` (called on the listener's thread) or
    iterate over the listener itself until ``stop()``. With ``paths=None`` all
    devices under ``directory`` are watched, except our own virtual ones.
    """

    def __init__(
        self,
        paths: list[str] | None = None,
        *,
        callback: Callable[[InputEvent], None] | None = None,
        open_device_fn: ReaderOpener | None = None,
        directory: Path = INPUT_DIR,
        on_error: ErrorCallback | None = None,
        rescan_s: float = RESCAN_INTERVAL_S,
    ) -> None:
        self._paths = [Path(path) for path in paths] if paths is not None else None
        self._callback = callback
        self._directory = directory
        self._on_error = on_error
        self._opener = open_device_fn or cast(ReaderOpener, open_device)
        self._rescan_s = rescan_s
        self._queue: queue.Queue[InputEvent | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._selector: selectors.BaseSelector = selectors.DefaultSelector()
        self._devices: dict[Path, DeviceReader] = {}
        self._ignored: set[Path] = set()
        self._failed: set[Path] = set()
        self._wake_r = self._wake_w = -1

    @property
    def device_count(self) -> int:
        """Number of devices currently being watched."""
        return len(self._devices)

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        """Open the devices and start listening; ``on_error`` gets the unreadable ones."""
        if self._thread is not None:
            raise RuntimeError("listener already running")
        self._stopping.clear()
        self._queue = queue.Queue()
        self._selector = selectors.DefaultSelector()
        self._wake_r, self._wake_w = os.pipe()
        self._selector.register(self._wake_r, selectors.EVENT_READ)
        self._open_devices()
        self._thread = threading.Thread(target=self._run, name="device-listener", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop listening and close all devices. Safe to call from the callback."""
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stopping.set()
        os.write(self._wake_w, b"x")
        if thread is not threading.current_thread():
            thread.join()

    def __enter__(self) -> DeviceListener:
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()

    def __iter__(self) -> Iterator[InputEvent]:
        while (event := self._queue.get()) is not None:
            yield event

    # -- internals ---------------------------------------------------------

    def _run(self) -> None:
        next_scan = time.monotonic() + self._rescan_s
        try:
            while not self._stopping.is_set():
                for key, _mask in self._selector.select(max(0.0, next_scan - time.monotonic())):
                    if isinstance(key.data, Path) and not self._stopping.is_set():
                        self._read(key.data)
                if time.monotonic() >= next_scan:
                    self._open_devices()
                    next_scan = time.monotonic() + self._rescan_s
        except Exception:
            logger.exception("device listener stopped unexpectedly")
        finally:
            for device in self._devices.values():
                with contextlib.suppress(OSError):
                    device.close()
            self._devices.clear()
            self._ignored.clear()
            self._failed.clear()
            self._selector.close()
            os.close(self._wake_r)
            os.close(self._wake_w)
            self._queue.put(None)

    def _open_devices(self) -> None:
        """Open what is not open yet, including devices plugged in since."""
        wanted = self._paths if self._paths is not None else device_paths(self._directory)
        self._ignored &= set(wanted)
        for path in wanted:
            if path in self._devices or path in self._ignored:
                continue
            try:
                device = self._opener(path)
            except OSError as exc:
                # Retried on the next scan: a freshly plugged device is not
                # readable until udev has set its permissions.
                if path not in self._failed:
                    self._failed.add(path)
                    logger.warning("could not open %s: %s", path, exc)
                    if self._on_error is not None:
                        self._on_error(path, exc)
                continue
            self._failed.discard(path)
            if self._paths is None and is_own_device(device):
                device.close()
                self._ignored.add(path)
                continue
            self._devices[path] = device
            self._selector.register(device.fileno(), selectors.EVENT_READ, path)
            logger.debug("listening on %s (%s)", path, device.name)

    def _read(self, path: Path) -> None:
        device = self._devices[path]
        try:
            for event in device.read():
                if event.type == ecodes.EV_SYN:
                    continue
                normalized = _normalize(event, str(path))
                if self._callback is not None:
                    self._callback(normalized)
                else:
                    self._queue.put(normalized)
                if self._stopping.is_set():
                    return
        except BlockingIOError:
            return
        except OSError:
            logger.info("device disconnected: %s", path)
            del self._devices[path]
            self._selector.unregister(device)
            with contextlib.suppress(OSError):
                device.close()
