"""Cyclic scan executor for the pure-Python logic engine.

One scan cycle runs in three phases:

1. Timer blocks receive the time since the previous cycle on their ``DT`` pin,
   then ``read_inputs`` injects external values into input pins (default: nothing;
   input pins not driven by a wire keep their last value).
2. evaluate every block in
   :meth:`WireGraph.topological_order` (predecessors first, deterministic).
3. ``write_outputs`` — collects output pin values to the outside (default:
   nothing).

The engine layer has no GUI or IO dependencies: IO providers are injected as
callables, which keeps the engine headless-testable (mock providers in tests,
evdev/uinput providers in the IO layer).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from time import monotonic

from input_automation.engine.block import Block
from input_automation.engine.pins import Pin
from input_automation.engine.wires import WireGraph

logger = logging.getLogger(__name__)

InputReader = Callable[[WireGraph], None]
OutputWriter = Callable[[WireGraph], None]

DEFAULT_CYCLE_TIME_S = 0.02

TIME_PIN = "DT"  # input pin through which timer blocks receive the elapsed time

_Step = tuple[Block, list[tuple[Pin, Pin]]]  # block, then (source, destination) pins


class ScanExecutor:
    """Fixed-cycle-time scan executor.

    ``cycle_time_s`` is the target period between cycle starts. If a cycle
    overruns the cycle time, the next cycle starts immediately (no negative
    sleep).
    """

    def __init__(
        self,
        graph: WireGraph,
        cycle_time_s: float = DEFAULT_CYCLE_TIME_S,
        *,
        read_inputs: InputReader | None = None,
        write_outputs: OutputWriter | None = None,
    ) -> None:
        if cycle_time_s <= 0:
            raise ValueError(f"cycle_time_s must be > 0, got {cycle_time_s!r}")
        self._graph = graph
        self._cycle_time_s = float(cycle_time_s)
        self._cycle_count = 0
        self._last_start: float | None = None
        self._plan: list[_Step] = []
        self._plan_revision: int | None = None
        self._time_pins: list[Pin] = []
        self._read_inputs = read_inputs or (lambda _graph: None)
        self._write_outputs = write_outputs or (lambda _graph: None)

    @property
    def graph(self) -> WireGraph:
        """The wire graph this executor scans."""
        return self._graph

    @property
    def cycle_time_s(self) -> float:
        """Target period between cycle starts, in seconds."""
        return self._cycle_time_s

    @property
    def cycle_count(self) -> int:
        """Number of completed scan cycles."""
        return self._cycle_count

    def run_once(self, dt: float | None = None) -> float:
        """Execute one scan cycle and return its actual duration in seconds.

        Phases: read inputs → evaluate blocks in topological order (propagating
        each block's outputs along its wires as it goes) → write outputs. Raise
        :exc:`WireCycleError` if the graph contains a cycle; propagate any
        exception raised by a block's :meth:`Block.evaluate`.

        ``dt`` is the time in seconds the timer blocks advance by. By default
        it is measured since the start of the previous cycle.
        """
        started = monotonic()
        if dt is None:
            dt = 0.0 if self._last_start is None else started - self._last_start
        self._last_start = started
        plan = self._current_plan()
        for pin in self._time_pins:
            pin.set(dt)
        self._read_inputs(self._graph)
        for block, copies in plan:
            block.evaluate()
            for src, dst in copies:
                dst.set(src.value)
        self._write_outputs(self._graph)
        self._cycle_count += 1
        duration = monotonic() - started
        logger.debug(
            "scan cycle %d: %d blocks evaluated, outputs written in %.4fs",
            self._cycle_count,
            len(plan),
            duration,
        )
        return duration

    def _current_plan(self) -> list[_Step]:
        """Evaluation order with the pins to copy after each block.

        Only rebuilt when the graph changed. Topological order guarantees that
        every wire delivers a value computed in the same cycle.
        """
        graph = self._graph
        if self._plan_revision == graph.revision:
            return self._plan
        order = graph.topological_order()
        wires = graph.wires()
        driven = {(wire.dst_block, wire.dst_pin) for wire in wires}
        plan: list[_Step] = []
        time_pins: list[Pin] = []
        for block_id in order:
            block = graph.block(block_id)
            copies = [
                (block.output(wire.src_pin), graph.block(wire.dst_block).input(wire.dst_pin))
                for wire in wires
                if wire.src_block == block_id
            ]
            plan.append((block, copies))
            pin = block.inputs.get(TIME_PIN)
            # A wired DT, or one set to a fixed step, stays under user control.
            if (
                pin is not None
                and (block_id, TIME_PIN) not in driven
                and (not pin.value or pin in self._time_pins)
            ):
                time_pins.append(pin)
        self._plan, self._time_pins = plan, time_pins
        self._plan_revision = graph.revision
        return plan

    def run_forever(self, stop_event: threading.Event) -> None:
        """Run cycles at fixed cycle time until ``stop_event`` is set."""
        while not stop_event.is_set():
            elapsed = self.run_once()
            remaining = self._cycle_time_s - elapsed
            if remaining > 0:
                stop_event.wait(remaining)
