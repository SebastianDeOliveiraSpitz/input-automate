"""Tests for the device listener with fake evdev devices (headless)."""

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from evdev import ecodes
from typer.testing import CliRunner

import input_automation.cli as cli_module
from input_automation.devices.discovery import OWN_VENDOR_ID
from input_automation.devices.listener import DeviceListener, InputEvent


class FakeDevice:
    """Behaves like evdev.InputDevice; a pipe makes it selectable."""

    def __init__(self, events: list[tuple[int, int, int]], name: str = "fake") -> None:
        self.name = name
        self.closed = False
        self.unplugged = False
        self._events = events
        self._r, self._w = os.pipe()
        self.wake()

    def wake(self) -> None:
        os.write(self._w, b"x")

    def fileno(self) -> int:
        return self._r

    def read(self) -> list[SimpleNamespace]:
        os.read(self._r, 1)
        if self.unplugged:
            raise OSError(19, "No such device")
        events, self._events = self._events, []
        return [
            SimpleNamespace(type=t, code=c, value=v, timestamp=lambda: 1.0) for t, c, v in events
        ]

    def close(self) -> None:
        self.closed = True


def _eventually(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 3
    while not check():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(0.005)


def _opener_for(devices: dict[str, object]) -> "object":
    def opener(path: Path) -> object:
        return devices[str(path)]

    return opener


def _collect(listener: DeviceListener, count: int) -> list[InputEvent]:
    events: list[InputEvent] = []
    for event in listener:
        events.append(event)
        if len(events) >= count:
            break
    return events


def test_key_press_release_repeat(tmp_path: Path) -> None:
    path = str(tmp_path / "event0")
    device = FakeDevice(
        [
            (ecodes.EV_KEY, ecodes.KEY_A, 1),
            (ecodes.EV_SYN, ecodes.SYN_REPORT, 0),
            (ecodes.EV_KEY, ecodes.KEY_A, 2),
            (ecodes.EV_KEY, ecodes.KEY_A, 0),
        ]
    )
    with DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    ) as listener:
        events = _collect(listener, 3)

    # SYN_REPORT is filtered out
    assert len(events) == 3
    assert [e.action for e in events] == ["press", "repeat", "release"]
    assert [e.code_name for e in events] == ["KEY_A", "KEY_A", "KEY_A"]
    assert all(e.etype == "key" for e in events)
    assert all(e.path == path for e in events)


def test_motion_and_wheel_actions(tmp_path: Path) -> None:
    path = str(tmp_path / "event1")
    device = FakeDevice(
        [
            (ecodes.EV_REL, ecodes.REL_X, 10),
            (ecodes.EV_REL, ecodes.REL_Y, -5),
            (ecodes.EV_REL, ecodes.REL_WHEEL, 1),
        ]
    )
    with DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    ) as listener:
        events = _collect(listener, 3)

    assert [e.action for e in events] == ["motion", "motion", "wheel"]
    assert [e.code_name for e in events] == ["REL_X", "REL_Y", "REL_WHEEL"]


def test_abs_change_action(tmp_path: Path) -> None:
    path = str(tmp_path / "event2")
    device = FakeDevice([(ecodes.EV_ABS, ecodes.ABS_X, 512)])
    with DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    ) as listener:
        events = _collect(listener, 1)

    assert events[0].action == "change"
    assert events[0].code_name == "ABS_X"


def test_unknown_type_maps_to_raw(tmp_path: Path) -> None:
    path = str(tmp_path / "event3")
    device = FakeDevice([(ecodes.EV_MSC, ecodes.MSC_SCAN, 30)])
    with DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    ) as listener:
        events = _collect(listener, 1)

    assert events[0].etype == "type4"  # EV_MSC
    assert events[0].action == "raw"


def test_callback_receives_events(tmp_path: Path) -> None:
    path = str(tmp_path / "event0")
    device = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_B, 1)])
    received: list[InputEvent] = []
    with DeviceListener(
        [path],
        callback=received.append,
        open_device_fn=_opener_for({path: device}),  # type: ignore[arg-type]
    ):
        _eventually(lambda: bool(received))

    assert len(received) == 1
    assert received[0].code_name == "KEY_B"
    assert received[0].action == "press"


def test_stop_closes_devices_and_ends_iteration(tmp_path: Path) -> None:
    path = str(tmp_path / "event0")
    device = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_A, 1)])
    listener = DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    )
    listener.start()
    events = _collect(listener, 1)
    listener.stop()

    assert events[0].action == "press"
    assert device.closed is True
    assert list(listener) == []


def test_all_devices_in_the_directory_except_our_own(tmp_path: Path) -> None:
    keyboard = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_C, 1)])
    own = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_D, 1)])
    own.info = SimpleNamespace(vendor=OWN_VENDOR_ID)  # type: ignore[attr-defined]
    devices = {str(tmp_path / "event0"): own, str(tmp_path / "event1"): keyboard}
    for path in devices:
        Path(path).touch()
    with DeviceListener(
        open_device_fn=_opener_for(devices),  # type: ignore[arg-type]
        directory=tmp_path,
    ) as listener:
        events = _collect(listener, 1)

    assert [event.code_name for event in events] == ["KEY_C"]
    assert own.closed


def test_names_with_aliases_are_plain_strings(tmp_path: Path) -> None:
    path = str(tmp_path / "event0")
    codes = (ecodes.BTN_LEFT, ecodes.KEY_MUTE, ecodes.BTN_SOUTH)
    device = FakeDevice([(ecodes.EV_KEY, code, 1) for code in codes])
    with DeviceListener(
        [path], open_device_fn=_opener_for({path: device})  # type: ignore[arg-type]
    ) as listener:
        events = _collect(listener, 3)
    assert [event.code_name for event in events] == ["BTN_LEFT", "KEY_MUTE", "BTN_SOUTH"]


def test_can_be_stopped_from_its_callback(tmp_path: Path) -> None:
    path = str(tmp_path / "event0")
    device = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_A, 1), (ecodes.EV_KEY, ecodes.KEY_B, 1)])
    seen: list[str] = []

    def on_event(event: InputEvent) -> None:
        seen.append(event.code_name)
        listener.stop()

    listener = DeviceListener(
        [path],
        callback=on_event,
        open_device_fn=_opener_for({path: device}),  # type: ignore[arg-type]
    )
    listener.start()
    _eventually(lambda: device.closed)
    assert seen == ["KEY_A"]


def test_hotplug_and_unplug(tmp_path: Path) -> None:
    devices: dict[str, object] = {}
    with DeviceListener(
        open_device_fn=_opener_for(devices),  # type: ignore[arg-type]
        directory=tmp_path,
        rescan_s=0.02,
    ) as listener:
        first = FakeDevice([(ecodes.EV_KEY, ecodes.KEY_A, 1)])
        devices[str(tmp_path / "event0")] = first
        (tmp_path / "event0").touch()
        assert _collect(listener, 1)[0].code_name == "KEY_A"
        (tmp_path / "event0").unlink()
        first.unplugged = True
        first.wake()
        _eventually(lambda: first.closed)


def test_unreadable_device_is_reported_once(tmp_path: Path) -> None:
    (tmp_path / "event0").touch()
    errors: list[str] = []

    def denied(path: Path) -> object:
        raise PermissionError(13, "Permission denied")

    with DeviceListener(
        open_device_fn=denied,  # type: ignore[arg-type]
        directory=tmp_path,
        on_error=lambda path, _exc: errors.append(path.name),
        rescan_s=0.01,
    ):
        time.sleep(0.05)
    assert errors == ["event0"]


def test_describe_format(tmp_path: Path) -> None:
    event = InputEvent(
        ts=1700000000.123,
        path="/dev/input/event0",
        etype="key",
        code=30,
        code_name="KEY_A",
        value=1,
        action="press",
    )
    text = event.describe()
    assert "KEY_A" in text
    assert "press" in text
    assert "/dev/input/event0" in text
    assert event.as_dict()["action"] == "press"


def test_monitor_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    event = InputEvent(
        ts=1700000000.0,
        path="/dev/input/event0",
        etype="key",
        code=30,
        code_name="KEY_A",
        value=1,
        action="press",
    )

    class FakeListenerForCli:
        def __init__(self, paths: list[str] | None, on_error: object = None) -> None:
            self.paths = paths
            self.on_error = on_error

        def __enter__(self) -> "FakeListenerForCli":
            return self

        def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
            pass

        def __iter__(self) -> Iterator[InputEvent]:
            return iter([event])

    monkeypatch.setattr(cli_module, "DeviceListener", FakeListenerForCli)
    result = CliRunner().invoke(cli_module.app, ["monitor", "/dev/input/event0"])

    assert result.exit_code == 0
    assert "KEY_A" in result.output
    assert "press" in result.output

    json_result = CliRunner().invoke(cli_module.app, ["monitor", "--json"])
    assert json_result.exit_code == 0
    assert '"code_name": "KEY_A"' in json_result.output
