"""uinput output provider: write engine ``OUTPUT`` block pins to virtual
evdev devices (T8).

Pass an instance as ``write_outputs`` to
:class:`input_automation.engine.ScanExecutor`; each cycle it reads the graph's
``OUTPUT`` blocks and sends what changed through one uinput device per
``DEVICE`` name. A held key is sent once, so the kernel is not flooded.

Device creation goes through an injectable opener, so tests run with a
recording fake and no real device.
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from typing import Protocol

from evdev import ecodes

from input_automation.devices.keys import resolve_evdev_code
from input_automation.engine.block import Block
from input_automation.engine.wires import WireGraph
from input_automation.output.virtual import SETTLE_S, create_uinput_device, uinput_available

logger = logging.getLogger(__name__)

__all__ = ["DEFAULT_DEVICE", "UinputOutputProvider"]

DEFAULT_DEVICE = "virtual-keyboard"

_Event = tuple[int, int]  # event type, code

ABS_RANGE = (0, 255)

_POINTER: tuple[_Event, ...] = (
    (ecodes.EV_KEY, ecodes.BTN_LEFT),
    (ecodes.EV_REL, ecodes.REL_X),
    (ecodes.EV_REL, ecodes.REL_Y),
)


class _DeviceWriter(Protocol):
    """The uinput device surface the provider needs: emit + close/destroy."""

    def emit(self, event: tuple[int, int], value: int, syn: bool = True) -> None: ...


def _resolve_event(code_name: str) -> _Event | None:
    """Resolve ``code_name`` to ``(event_type, code)``; ``None`` if unknown."""
    code = resolve_evdev_code(code_name)
    if code is None:
        return None
    if code_name.startswith("ABS_"):
        return ecodes.EV_ABS, code
    if code_name.startswith("REL_"):
        return ecodes.EV_REL, code
    return ecodes.EV_KEY, code


class UinputOutputProvider:
    """Write ``OUTPUT`` block pins to virtual uinput devices.

    Called once per scan cycle as ``write_outputs(graph)``. Each OUTPUT block
    names a virtual device (``DEVICE`` pin, empty for :data:`DEFAULT_DEVICE`) and
    an evdev code (``CODE`` pin):

    - keys and buttons are down while ``Q`` is true,
    - absolute axes are at ``VALUE`` while ``Q`` is true, else at 0,
    - relative axes move by ``VALUE`` in every cycle in which ``Q`` is true.

    Several blocks may drive the same key: it is down while any of them wants
    it down. :meth:`close` releases everything and removes the devices.
    """

    def __init__(
        self,
        *,
        open_device_fn: Callable[[str, list[tuple[int, ...]]], _DeviceWriter] | None = None,
    ) -> None:
        self._opener = open_device_fn or self._open_real
        self._settle_s = SETTLE_S if open_device_fn is None else 0.0
        self._devices: dict[str, _DeviceWriter] = {}
        self._last: dict[tuple[str, _Event], int] = {}
        self._failed: dict[str, str] = {}

    @property
    def problems(self) -> list[str]:
        """Human-readable reasons why some outputs cannot work."""
        return [f"cannot create {name}: {reason}" for name, reason in self._failed.items()]

    def open(self, graph: WireGraph) -> None:
        """Create the devices ``graph`` needs and wait until they are usable.

        Happens by itself in the first cycle; calling it before keeps the
        waiting out of the cycle.
        """
        self._open_devices(self._wanted(graph))

    def close(self) -> None:
        """Release held keys and remove every virtual device."""
        for name, device in self._devices.items():
            with contextlib.suppress(OSError):
                for (owner, event), value in self._last.items():
                    if owner == name and value and event[0] == ecodes.EV_KEY:
                        device.emit(event, 0)
            # python-uinput has destroy(), fakes have close()
            closer = getattr(device, "close", None) or getattr(device, "destroy", None)
            if closer is not None:
                with contextlib.suppress(OSError):
                    closer()
        self._devices.clear()
        self._last.clear()
        self._failed.clear()

    # -- write_outputs seam ------------------------------------------------

    def __call__(self, graph: WireGraph) -> None:
        """Send what changed since the previous cycle."""
        wanted = self._wanted(graph)
        self._open_devices(wanted)
        for name, targets in wanted.items():
            device = self._devices.get(name)
            if device is None:
                continue
            for event, blocks in targets.items():
                # With several active blocks the largest value counts.
                value = max((self._value(event[0], block) for block in blocks), key=abs)
                key = (name, event)
                if event[0] == ecodes.EV_REL:
                    if value == 0:
                        continue
                elif self._last.get(key) == value:
                    continue
                try:
                    device.emit(event, value)
                except OSError as exc:
                    logger.warning("sending to %s failed: %s", name, exc)
                    continue
                self._last[key] = value
                # Deliberately without the key: logs must not reveal keystrokes.
                logger.debug("%s [%s]: value=%d", name, blocks[0].id, value)

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _wanted(graph: WireGraph) -> dict[str, dict[_Event, list[Block]]]:
        """The configured OUTPUT blocks by device name and event."""
        wanted: dict[str, dict[_Event, list[Block]]] = {}
        for block_id in graph.blocks():
            block = graph.block(block_id)
            if block.type_name != "OUTPUT":
                continue
            name = str(block.input("DEVICE").value or DEFAULT_DEVICE)
            event = _resolve_event(str(block.input("CODE").value or ""))
            if event is None:
                logger.debug("OUTPUT block %s: CODE not configured, skipping", block_id)
                continue
            wanted.setdefault(name, {}).setdefault(event, []).append(block)
        return wanted

    def _open_devices(self, wanted: dict[str, dict[_Event, list[Block]]]) -> None:
        opened = False
        for name, targets in wanted.items():
            if name in self._devices or name in self._failed:
                continue
            try:
                self._devices[name] = self._opener(name, self._build_specs(set(targets)))
            except Exception as exc:  # noqa: BLE001 - a bad device must never abort a scan cycle
                self._failed[name] = str(exc)
                logger.warning("cannot open uinput device %s: %s", name, exc)
                continue
            opened = True
        if opened:
            time.sleep(self._settle_s)

    @staticmethod
    def _open_real(name: str, specs: list[tuple[int, ...]]) -> _DeviceWriter:
        usable, hint = uinput_available()
        if not usable:
            raise OSError(hint)
        return create_uinput_device(specs, name)

    @staticmethod
    def _build_specs(events: set[_Event]) -> list[tuple[int, ...]]:
        """uinput.Device capabilities: ``(type, code)`` per key or relative axis
        and ``(type, code, min, max, fuzz, flat)`` per absolute axis.
        """
        if any(etype == ecodes.EV_REL for etype, _code in events):
            # The desktop only accepts a wheel or an axis from a complete mouse.
            events = events.union(_POINTER)
        return [
            (*event, *ABS_RANGE, 0, 0) if event[0] == ecodes.EV_ABS else event
            for event in sorted(events)
        ]

    @staticmethod
    def _value(etype: int, block: Block) -> int:
        """What ``block`` wants to send: ``VALUE`` while ``Q`` is true, else 0."""
        if not block.input("Q").value:
            return 0
        raw = block.input("VALUE").value
        value = int(raw) if isinstance(raw, (int, float)) else 1
        if etype == ecodes.EV_KEY:
            return int(value != 0)
        if etype == ecodes.EV_ABS:
            return max(ABS_RANGE[0], min(ABS_RANGE[1], value))
        return value
