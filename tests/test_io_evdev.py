"""evdev INPUT block + EvdevInputProvider: headless, fake devices only.

The provider polls via non-blocking ioctls (active_keys / absinfo), so every
test uses an evdev-like fake — no real /dev/input device required (T7).
"""

from __future__ import annotations

import errno
from pathlib import Path
from types import SimpleNamespace

from evdev import ecodes

from input_automation.devices.discovery import OWN_VENDOR_ID
from input_automation.engine import (
    Block,
    Pin,
    PinDirection,
    PinDType,
    ScanExecutor,
    WireGraph,
)
from input_automation.engine.io_blocks import InputBlock
from input_automation.io.evdev import EvdevInputProvider, code_names, resolve_evdev_code


class _AbsInfo:
    """Minimal AbsInfo stand-in: evdev returns a namedtuple with .value."""

    def __init__(self, value: int) -> None:
        self.value = value


class _FakeDevice:
    """evdev-like device: programmable key state and axis values."""

    def __init__(
        self,
        name: str,
        pressed: frozenset[int] = frozenset(),
        axes: dict[int, int] | None = None,
        *,
        fail_open: bool = False,
    ) -> None:
        self.name = name
        self.phys = ""
        self.fd = 7
        self._pressed = set(pressed)
        self._axes = dict(axes or {})
        self.closed = False
        self.fail_open = fail_open
        self.queued: list[tuple[int, int, int]] = []
        self.unplugged = False

    def capabilities(self, verbose: bool = False) -> dict[int, list[int]]:
        caps: dict[int, list[int]] = {ecodes.EV_KEY: sorted(self._pressed)}
        if self._axes:
            caps[ecodes.EV_ABS] = sorted(self._axes)
        return caps

    def active_keys(self) -> set[int]:
        return set(self._pressed)

    def absinfo(self, axis: int) -> _AbsInfo:
        return _AbsInfo(self._axes.get(axis, 0))

    def read(self) -> list[SimpleNamespace]:
        if self.unplugged:
            raise OSError(errno.ENODEV, "No such device")
        if not self.queued:
            raise BlockingIOError
        events, self.queued = self.queued, []
        return [SimpleNamespace(type=t, code=c, value=v) for t, c, v in events]

    def close(self) -> None:
        self.closed = True


class _And(Block):
    type_name = "AND"
    input_pins = (
        Pin("IN1", PinDirection.INPUT, PinDType.BOOL),
        Pin("IN2", PinDirection.INPUT, PinDType.BOOL),
    )
    output_pins = (Pin("Q", PinDirection.OUTPUT, PinDType.BOOL),)

    def evaluate(self) -> None:
        self.output("Q").set(
            bool(self.input("IN1").value) and bool(self.input("IN2").value)
        )


def _input_block(device: str, code: str | None, block_id: str = "in1") -> InputBlock:
    block = InputBlock(block_id)
    block.input("DEVICE").set(device)
    block.input("CODE").set(code)
    return block


def _run_once(provider: EvdevInputProvider, **blocks: Block) -> None:
    graph = WireGraph()
    for block in blocks.values():
        graph.add_block(block)
    ScanExecutor(graph, read_inputs=provider).run_once()


# -- code resolution -----------------------------------------------------

def test_resolve_evdev_code_canonical_names() -> None:
    assert resolve_evdev_code("KEY_Q") == ecodes.KEY_Q
    assert resolve_evdev_code("BTN_LEFT") == ecodes.BTN_LEFT
    assert resolve_evdev_code("ABS_X") == ecodes.ABS_X


def test_resolve_evdev_code_short_key_form() -> None:
    assert resolve_evdev_code("q") == ecodes.KEY_Q
    assert resolve_evdev_code("Q") == ecodes.KEY_Q


def test_resolve_evdev_code_unknown() -> None:
    assert resolve_evdev_code("NOT_A_CODE") is None
    assert resolve_evdev_code("") is None
    assert resolve_evdev_code(None) is None


# -- INPUT block ---------------------------------------------------------

def test_input_block_pins() -> None:
    block = InputBlock("in1")
    assert block.type_name == "INPUT"
    assert set(block.inputs) == {"DEVICE", "CODE"}
    assert set(block.outputs) == {"Q", "VALUE"}
    assert block.input("DEVICE").dtype is PinDType.STRING
    assert block.input("CODE").dtype is PinDType.STRING
    assert block.output("Q").dtype is PinDType.BOOL
    assert block.output("VALUE").dtype is PinDType.INT
    assert block.input("DEVICE").value == ""
    assert block.input("CODE").value == ""
    assert block.output("VALUE").value == 0
    assert block.output("Q").value is None


def test_input_block_evaluate_is_pass_through() -> None:
    block = _input_block("/dev/input/event0", "KEY_Q")
    block.output("Q").set(True)
    block.output("VALUE").set(1)
    block.evaluate()
    # outputs hold whatever the IO provider wrote; evaluate changes nothing
    assert block.output("Q").value is True
    assert block.output("VALUE").value == 1


def test_input_block_registered_in_default_registry() -> None:
    from input_automation.engine import default_registry

    assert default_registry.get("INPUT") is InputBlock


# -- provider: keys/buttons ----------------------------------------------

def test_provider_writes_key_state() -> None:
    key_q = ecodes.KEY_Q
    device = _FakeDevice("event0", pressed=frozenset({key_q}))
    provider = EvdevInputProvider(open_device_fn=lambda path: device)

    source = _input_block("/dev/input/event0", "KEY_Q")
    and1 = _And("and1")
    and1.input("IN2").set(True)

    graph = WireGraph()
    graph.add_block(source)
    graph.add_block(and1)
    graph.connect("in1", "Q", "and1", "IN1")
    executor = ScanExecutor(graph, read_inputs=provider)

    executor.run_once()
    assert source.output("Q").value is True
    assert source.output("VALUE").value == 1
    assert and1.output("Q").value is True

    device._pressed = set()
    executor.run_once()
    assert source.output("Q").value is False
    assert source.output("VALUE").value == 0
    assert and1.output("Q").value is False


def test_provider_unknown_code_safe() -> None:
    provider = EvdevInputProvider(open_device_fn=lambda path: _FakeDevice("event0"))
    block = _input_block("/dev/input/event0", "NOT_A_CODE")
    _run_once(provider, in1=block)
    assert block.output("Q").value is False
    assert block.output("VALUE").value == 0


def test_provider_unopenable_device_safe() -> None:
    def boom(path: str) -> _FakeDevice:
        raise OSError("permission denied")

    provider = EvdevInputProvider(open_device_fn=boom)
    block = _input_block("/dev/input/event9", "KEY_Q")
    _run_once(provider, in1=block)
    assert block.output("Q").value is False
    assert block.output("VALUE").value == 0


def test_provider_no_input_blocks() -> None:
    provider = EvdevInputProvider(open_device_fn=lambda path: _FakeDevice("event0"))
    _run_once(provider)  # empty graph must not raise


# -- provider: absolute axes ---------------------------------------------

def test_provider_axis_state() -> None:
    device = _FakeDevice("event0", axes={ecodes.ABS_X: 42})
    provider = EvdevInputProvider(open_device_fn=lambda path: device)
    block = _input_block("/dev/input/event0", "ABS_X")
    _run_once(provider, in1=block)
    assert block.output("Q").value is True
    assert block.output("VALUE").value == 42


def test_provider_axis_at_center() -> None:
    device = _FakeDevice("event0", axes={ecodes.ABS_X: 0})
    provider = EvdevInputProvider(open_device_fn=lambda path: device)
    block = _input_block("/dev/input/event0", "ABS_X")
    _run_once(provider, in1=block)
    assert block.output("Q").value is False
    assert block.output("VALUE").value == 0


class TestCodeNames:
    def test_includes_common_keys_and_buttons(self) -> None:
        names = code_names()
        assert "KEY_A" in names
        assert "KEY_Q" in names
        assert "BTN_LEFT" in names
        assert "BTN_RIGHT" in names
        assert "ABS_X" in names

    def test_every_name_resolves_back_to_its_code(self) -> None:
        for name in code_names():
            assert resolve_evdev_code(name) is not None

    def test_short_key_form_resolves(self) -> None:
        assert resolve_evdev_code("q") == resolve_evdev_code("KEY_Q")
        assert resolve_evdev_code("z") == resolve_evdev_code("KEY_Z")

    def test_unknown_inputs_return_none(self) -> None:
        assert resolve_evdev_code("") is None
        assert resolve_evdev_code("NOT_A_CODE") is None
        assert resolve_evdev_code(42) is None


# -- provider: events between cycles, device lookup, unplugging ------------


class _Bench:
    """A fake /dev/input directory."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.devices: dict[str, _FakeDevice] = {}
        self.opened: list[str] = []

    def plug(self, number: int, device: _FakeDevice) -> str:
        path = self.directory / f"event{number}"
        path.touch()
        self.devices[str(path)] = device
        return str(path)

    def open(self, path: str) -> _FakeDevice:
        self.opened.append(path)
        if path not in self.devices:
            raise PermissionError(errno.EACCES, "Permission denied")
        return self.devices[path]

    def provider(self) -> EvdevInputProvider:
        return EvdevInputProvider(
            open_device_fn=self.open, directory=self.directory, rescan_s=0.0
        )


def test_tap_shorter_than_a_cycle_is_seen_once(tmp_path) -> None:
    bench = _Bench(tmp_path)
    device = _FakeDevice("Keyboard")
    block = _input_block(bench.plug(1, device), "KEY_Q")
    provider = bench.provider()
    device.queued = [(ecodes.EV_KEY, ecodes.KEY_Q, 1), (ecodes.EV_KEY, ecodes.KEY_Q, 0)]
    _run_once(provider, in1=block)
    assert block.output("Q").value is True
    _run_once(provider, in1=block)
    assert block.output("Q").value is False


def test_relative_movement_is_summed_per_cycle(tmp_path) -> None:
    bench = _Bench(tmp_path)
    device = _FakeDevice("Mouse")
    block = _input_block(bench.plug(1, device), "REL_WHEEL")
    provider = bench.provider()
    device.queued = [(ecodes.EV_REL, ecodes.REL_WHEEL, -1)] * 3
    _run_once(provider, in1=block)
    assert (block.output("Q").value, block.output("VALUE").value) == (True, -3)
    _run_once(provider, in1=block)
    assert (block.output("Q").value, block.output("VALUE").value) == (False, 0)


def test_key_is_not_confused_with_axis_of_the_same_number(tmp_path) -> None:
    bench = _Bench(tmp_path)
    device = _FakeDevice("Gamepad", axes={ecodes.KEY_Q: 128})  # ABS_HAT0X == KEY_Q == 16
    block = _input_block(bench.plug(1, device), "KEY_Q")
    _run_once(bench.provider(), in1=block)
    assert block.output("Q").value is False


def test_device_by_name_and_any_device(tmp_path) -> None:
    bench = _Bench(tmp_path)
    bench.plug(1, _FakeDevice("Keyboard A"))
    bench.plug(2, _FakeDevice("Keyboard B", pressed=frozenset({ecodes.KEY_Q})))
    blocks = {
        "a": _input_block("Keyboard A", "KEY_Q", "a"),
        "b": _input_block("Keyboard B", "KEY_Q", "b"),
        "any": _input_block("", "KEY_Q", "any"),
        "gone": _input_block("Keyboard C", "KEY_Q", "gone"),
    }
    provider = bench.provider()
    _run_once(provider, **blocks)
    assert {name: block.output("Q").value for name, block in blocks.items()} == {
        "a": False,
        "b": True,
        "any": True,
        "gone": False,
    }
    assert provider.problems == ["input device not found: Keyboard C"]


def test_own_virtual_device_only_counts_when_asked_for(tmp_path) -> None:
    bench = _Bench(tmp_path)
    own = _FakeDevice("virtual-keyboard", pressed=frozenset({ecodes.KEY_Q}))
    own.info = SimpleNamespace(vendor=OWN_VENDOR_ID)
    path = bench.plug(1, own)
    block = _input_block("", "KEY_Q")
    _run_once(bench.provider(), in1=block)
    assert block.output("Q").value is False
    explicit = _input_block(path, "KEY_Q")
    anywhere = _input_block("", "KEY_Q", "in2")
    _run_once(bench.provider(), in1=explicit, in2=anywhere)
    assert explicit.output("Q").value is True
    assert anywhere.output("Q").value is False


def test_unplugging_releases_the_key_and_replugging_works(tmp_path) -> None:
    bench = _Bench(tmp_path)
    device = _FakeDevice("Keyboard", pressed=frozenset({ecodes.KEY_Q}))
    path = bench.plug(1, device)
    block = _input_block("Keyboard", "KEY_Q")
    provider = bench.provider()
    _run_once(provider, in1=block)
    device.unplugged = True
    Path(path).unlink()
    _run_once(provider, in1=block)
    assert block.output("Q").value is False
    assert device.closed
    bench.plug(2, _FakeDevice("Keyboard", pressed=frozenset({ecodes.KEY_Q})))
    _run_once(provider, in1=block)
    assert block.output("Q").value is True


def test_unreadable_device_is_not_retried_every_cycle(tmp_path) -> None:
    bench = _Bench(tmp_path)
    (tmp_path / "event1").touch()
    provider = EvdevInputProvider(open_device_fn=bench.open, directory=tmp_path)
    for _ in range(5):
        _run_once(provider, in1=_input_block("", "KEY_Q"))
    assert len(bench.opened) == 1
    assert "Permission denied" in provider.problems[0]
