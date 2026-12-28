"""evdev input provider: device state for the engine's ``INPUT`` blocks (T7).

Pass an instance as ``read_inputs`` to
:class:`input_automation.engine.ScanExecutor`; each cycle it polls the devices
the ``INPUT`` blocks refer to and writes their ``Q``/``VALUE`` output pins.

Never blocks. What is held down comes from the kernel's key state, and the
events queued since the previous cycle add what the state alone cannot show:
taps shorter than a cycle and the movement of relative axes. A missing or
misbehaving device reads as "nothing pressed" and never aborts a scan cycle;
:attr:`EvdevInputProvider.problems` tells what is wrong.
"""

from __future__ import annotations

import contextlib
import errno
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Protocol, cast

from evdev import ecodes

from input_automation.devices.discovery import (
    INPUT_DIR,
    device_paths,
    is_own_device,
    open_device,
)
from input_automation.devices.keys import code_names, resolve_evdev_code
from input_automation.engine.block import Block
from input_automation.engine.wires import WireGraph

logger = logging.getLogger(__name__)

__all__ = ["EvdevInputProvider", "code_names", "resolve_evdev_code"]

RESCAN_INTERVAL_S = 2.0


class _AbsInfo(Protocol):
    value: int


class _Event(Protocol):
    type: int
    code: int
    value: int


class DeviceReader(Protocol):
    """The evdev device surface the provider needs. ``read`` must not block."""

    name: str

    def active_keys(self) -> Iterable[int]: ...

    def absinfo(self, axis: int) -> _AbsInfo: ...

    def read(self) -> Iterable[_Event]: ...

    def close(self) -> None: ...


@dataclass(frozen=True)
class _Snapshot:
    """What one device did since the previous cycle."""

    device: DeviceReader
    keys: frozenset[int]
    moved: dict[int, int]

    def value(self, etype: int, code: int) -> int:
        if etype == ecodes.EV_KEY:
            return int(code in self.keys)
        if etype == ecodes.EV_REL:
            return self.moved.get(code, 0)
        try:
            return int(self.device.absinfo(code).value)
        except OSError:  # the device does not have this axis
            return 0


def _event_type(code_name: str) -> int:
    prefixes = {"ABS_": ecodes.EV_ABS, "REL_": ecodes.EV_REL}
    return prefixes.get(code_name[:4], ecodes.EV_KEY)


class EvdevInputProvider:
    """Poll evdev devices and drive ``INPUT`` block output pins.

    Called once per scan cycle as ``read_inputs(graph)``. A block's ``DEVICE``
    is a path (``/dev/input/event3``), a device name (which, unlike the path,
    stays the same after a reboot), or empty for any device. Devices are
    opened when first needed, and again after they were unplugged.
    """

    def __init__(
        self,
        *,
        open_device_fn: Callable[[str], DeviceReader] | None = None,
        directory: Path = INPUT_DIR,
        rescan_s: float = RESCAN_INTERVAL_S,
    ) -> None:
        self._opener = open_device_fn or (lambda path: cast(DeviceReader, open_device(Path(path))))
        self._directory = directory
        self._rescan_s = rescan_s
        self._devices: dict[str, DeviceReader] = {}
        self._ignored: set[str] = set()
        self._failed: dict[str, str] = {}
        self._missing: set[str] = set()
        self._next_scan = 0.0

    @property
    def problems(self) -> list[str]:
        """Human-readable reasons why some inputs cannot work right now."""
        found = [f"cannot read {path}: {reason}" for path, reason in self._failed.items()]
        return found + [f"input device not found: {name}" for name in sorted(self._missing)]

    def close(self) -> None:
        """Close every open device."""
        for device in self._devices.values():
            with contextlib.suppress(OSError):
                device.close()
        self._devices.clear()
        self._ignored.clear()
        self._failed.clear()
        self._missing.clear()
        self._next_scan = 0.0

    # -- read_inputs seam -------------------------------------------------

    def __call__(self, graph: WireGraph) -> None:
        """Poll the wanted devices and write the matching blocks."""
        wanted: list[tuple[Block, str, int, int]] = []
        for block_id in graph.blocks():
            block = graph.block(block_id)
            if block.type_name != "INPUT":
                continue
            name = str(block.input("CODE").value or "")
            code = resolve_evdev_code(name)
            if code is None:
                self._write(block, 0)
                continue
            wanted.append((block, str(block.input("DEVICE").value or ""), _event_type(name), code))
        if not wanted:
            return
        self._open_devices({spec for _block, spec, _type, _code in wanted})
        snapshots = self._snapshots()
        for block, spec, etype, code in wanted:
            values = [
                snapshot.value(etype, code)
                for path, snapshot in snapshots.items()
                if spec in (path, snapshot.device.name)
                or (not spec and not is_own_device(snapshot.device))
            ]
            # Of several devices, the one deflected furthest counts.
            self._write(block, max(values, key=abs, default=0))

    # -- internals --------------------------------------------------------

    def _paths(self) -> list[str]:
        """All device paths there are."""
        return [str(path) for path in device_paths(self._directory)]

    def _open_devices(self, specs: set[str]) -> None:
        """Open what ``specs`` refer to and is not open yet."""
        if monotonic() < self._next_scan:
            return
        self._next_scan = monotonic() + self._rescan_s
        explicit = {spec for spec in specs if spec.startswith("/")}
        paths = [*sorted(explicit)]
        if specs - explicit:  # names and "any" need to look at every device
            existing = self._paths()
            self._ignored &= set(existing)
            paths += [path for path in existing if path not in explicit]
        self._failed = {path: why for path, why in self._failed.items() if path in paths}
        for path in paths:
            if path in self._devices or (path in self._ignored and path not in explicit):
                continue
            try:
                device = self._opener(path)
            except OSError as exc:
                if path not in self._failed:
                    logger.warning("cannot open input device %s: %s", path, exc)
                self._failed[path] = exc.strerror or str(exc)
                continue
            self._failed.pop(path, None)
            if path not in explicit and is_own_device(device):
                device.close()
                self._ignored.add(path)
                continue
            self._devices[path] = device
        names = {device.name for device in self._devices.values()}
        self._missing = {spec for spec in specs - explicit if spec and spec not in names}

    def _snapshots(self) -> dict[str, _Snapshot]:
        snapshots: dict[str, _Snapshot] = {}
        for path, device in list(self._devices.items()):
            tapped: set[int] = set()
            moved: dict[int, int] = {}
            try:
                with contextlib.suppress(BlockingIOError):  # nothing happened
                    for event in device.read():
                        if event.type == ecodes.EV_KEY and event.value == 1:
                            tapped.add(event.code)
                        elif event.type == ecodes.EV_REL:
                            moved[event.code] = moved.get(event.code, 0) + event.value
                held = device.active_keys()
            except OSError as exc:
                if exc.errno != errno.ENODEV:
                    logger.warning("input device %s failed: %s", path, exc)
                else:
                    logger.info("input device %s disconnected", path)
                del self._devices[path]
                with contextlib.suppress(OSError):
                    device.close()
                continue
            snapshots[path] = _Snapshot(device, frozenset(tapped.union(held)), moved)
        return snapshots

    @staticmethod
    def _write(block: Block, value: int) -> None:
        block.output("Q").set(value != 0)
        block.output("VALUE").set(value)
