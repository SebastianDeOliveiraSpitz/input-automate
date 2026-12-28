"""Headless execution of a :class:`Project` document through the scan engine.

This module is the thin bridge between the project schema layer and the pure
engine layer: it instantiates engine blocks from a project document (via the
block registry), applies schema pin defaults, connects the declared wires, and
runs the cyclic scan executor for a fixed number of cycles.

No GUI or IO dependencies — headless-testable by design.
"""

from __future__ import annotations

import time

from input_automation.engine import (
    Block,
    BlockRegistry,
    ScanExecutor,
    WireCycleError,
    WireGraph,
    WireGraphError,
    default_registry,
)
from input_automation.engine.pins import PinTypeError
from input_automation.engine.scan import DEFAULT_CYCLE_TIME_S, InputReader, OutputWriter
from input_automation.project import Block as SchemaBlock
from input_automation.project import Project


class ProjectRunError(ValueError):
    """Raised when a project document cannot be executed headless."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _apply_values(block: Block, schema_block: SchemaBlock) -> None:
    """Set the engine pins from the pin defaults, then from the parameters.

    Pins the block type does not have are skipped (files may come from another
    version), but an unknown parameter is an error: it is most likely a typo.
    """
    pins = {**block.outputs, **block.inputs}
    values = {pin.name: pin.default for pin in schema_block.pins if pin.name in pins}
    for name, value in schema_block.parameters.items():
        if name not in block.inputs:
            raise ProjectRunError(
                f"block {schema_block.id!r}: unknown parameter {name!r} "
                f"(expected one of {', '.join(block.inputs) or 'none'})"
            )
        values[name] = value
    for name, value in values.items():
        if value is None:
            continue
        try:
            pins[name].set(value)
        except PinTypeError as exc:
            raise ProjectRunError(
                f"block {schema_block.id!r}: pin {name!r} default {value!r}: {exc}"
            ) from exc


def build_graph(
    project: Project,
    registry: BlockRegistry | None = None,
) -> WireGraph:
    """Instantiate engine blocks for ``project`` and connect its wires.

    Block types are resolved through ``registry`` (defaults to
    :data:`input_automation.engine.default_registry`). Pin defaults and
    parameters are applied to the engine pins after construction.
    """
    registry = registry or default_registry
    graph = WireGraph()
    for schema_block in project.blocks:
        try:
            block = registry.create(schema_block.type, schema_block.id)
        except KeyError as exc:
            raise ProjectRunError(
                f"block {schema_block.id!r}: unknown block type "
                f"{schema_block.type!r}"
            ) from exc
        _apply_values(block, schema_block)
        graph.add_block(block)
    for wire in project.wires:
        try:
            graph.connect(
                wire.src_block,
                wire.src_pin,
                wire.dst_block,
                wire.dst_pin,
            )
        except WireGraphError as exc:
            raise ProjectRunError(
                f"wire {wire.src_block!r}.{wire.src_pin!r} -> "
                f"{wire.dst_block!r}.{wire.dst_pin!r}: {exc}"
            ) from exc
    return graph


def check_project(project: Project, registry: BlockRegistry | None = None) -> WireGraph:
    """Build ``project``'s graph and make sure it can run.

    Raise :class:`ProjectRunError` on unknown block types, invalid values,
    wiring problems, or a cyclic wire graph.
    """
    graph = build_graph(project, registry)
    try:
        graph.topological_order()
    except WireCycleError as exc:
        raise ProjectRunError("wire graph contains a cycle; refusing to run") from exc
    return graph


def run_project(
    project: Project,
    cycles: int = 1,
    registry: BlockRegistry | None = None,
    *,
    read_inputs: InputReader | None = None,
    write_outputs: OutputWriter | None = None,
    cycle_time_s: float = DEFAULT_CYCLE_TIME_S,
    paced: bool = False,
) -> dict[str, dict[str, object]]:
    """Execute ``project`` for ``cycles`` scan cycles.

    Optional ``read_inputs``/``write_outputs`` callables are injected into the
    scan engine (e.g. the evdev and uinput IO providers) so a project with
    INPUT/OUTPUT blocks talks to real devices; when omitted, input pins keep
    their defaults and outputs are discarded. Mock providers keep this
    headless-testable without any hardware.

    Cycles run back to back while timers see ``cycle_time_s`` per cycle, so a
    simulation is fast and repeatable. With ``paced`` they run in real time,
    which is what real devices need.

    Returns a mapping ``block_id -> {output_pin_name: value}`` with the pin
    values after the last cycle. Raises :class:`ProjectRunError` on unknown
    block types, wiring problems, or a cyclic wire graph.
    """
    if cycles < 1:
        raise ProjectRunError(f"cycles must be >= 1, got {cycles!r}")
    graph = check_project(project, registry)
    executor = ScanExecutor(
        graph, cycle_time_s, read_inputs=read_inputs, write_outputs=write_outputs
    )
    for _ in range(cycles):
        duration = executor.run_once(None if paced else cycle_time_s)
        if paced:
            time.sleep(max(0.0, cycle_time_s - duration))
    return {
        block_id: {
            name: pin.value
            for name, pin in graph.block(block_id).outputs.items()
        }
        for block_id in graph.blocks()
    }


__all__ = ["ProjectRunError", "build_graph", "check_project", "run_project"]
