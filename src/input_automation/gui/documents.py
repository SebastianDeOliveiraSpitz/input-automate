"""Conversion between the canvas and project files, and recently used files."""

from __future__ import annotations

import re
from collections.abc import Collection
from itertools import chain
from pathlib import Path

from PySide6.QtCore import QPointF, QSettings

from input_automation.gui.canvas import COLUMN_WIDTH, BlockCanvas
from input_automation.project import (
    Block as ProjectBlock,
)
from input_automation.project import (
    Pin as ProjectPin,
)
from input_automation.project import (
    Project,
)
from input_automation.project import (
    Wire as ProjectWire,
)
from input_automation.project.persistence import dump_project, parse_project
from input_automation.project.runner import check_project


def project_name(stem: str) -> str:
    """Derive a schema-valid project name from a file name stem."""
    name = re.sub(r"[^A-Za-z0-9_-]", "_", stem)
    name = re.sub(r"^[^A-Za-z0-9]+", "", name)
    return name or "project"


def canvas_to_project(canvas: BlockCanvas, name: str) -> Project:
    """Serialize ``canvas`` as a :class:`Project` (validates the graph first)."""
    graph = canvas.to_graph()
    blocks: list[ProjectBlock] = []
    for item in canvas.block_items():
        block = graph.block(item.block_id)
        pins: list[ProjectPin] = []
        for pin in chain(block.inputs.values(), block.outputs.values()):
            pins.append(
                ProjectPin(
                    name=pin.name,
                    direction=pin.direction,
                    dtype=pin.dtype,
                    default=pin.value,
                )
            )
        blocks.append(
            ProjectBlock(
                id=item.block_id,
                type=item.type_name,
                pins=pins,
                parameters=dict(item.parameters),
                position=(item.pos().x(), item.pos().y()),
            )
        )
    wires = [
        ProjectWire(
            src_block=src_block,
            src_pin=src_pin,
            dst_block=dst_block,
            dst_pin=dst_pin,
        )
        for src_block, src_pin, dst_block, dst_pin in canvas.wires()
    ]
    return Project(name=name, blocks=blocks, wires=wires)


def project_to_canvas(project: Project, canvas: BlockCanvas) -> None:
    """Paint ``project`` onto ``canvas``, replacing the current diagram.

    Raise an error, and leave the canvas as it is, if the project cannot run.
    """
    positions = {
        block.id: block.position for block in project.blocks if block.position is not None
    }
    canvas.from_graph(check_project(project), positions)


def copy_blocks(canvas: BlockCanvas, block_ids: Collection[str]) -> str:
    """The given blocks and the wires between them, as the text of a project file."""
    project = canvas_to_project(canvas, "blocks")
    blocks = [block for block in project.blocks if block.id in block_ids]
    wires = [w for w in project.wires if w.src_block in block_ids and w.dst_block in block_ids]
    return dump_project(project.model_copy(update={"blocks": blocks, "wires": wires}))


def paste_blocks(canvas: BlockCanvas, text: str) -> list[str]:
    """Add the blocks of a project text to ``canvas`` and select them.

    They keep their arrangement but move aside if they would cover others,
    and into view if they would be out of sight. Return their ids. Raise an
    error, and change nothing, if the text is not a usable project.
    """
    project = parse_project(text, source="clipboard")
    graph = check_project(project)
    if not project.blocks:
        raise ValueError("clipboard: no blocks")
    positions = {
        block.id: QPointF(*(block.position or (index * COLUMN_WIDTH, 0)))
        for index, block in enumerate(project.blocks)
    }
    positions = canvas.free_positions(positions)
    new_ids: dict[str, str] = {}
    for block in project.blocks:
        # Also covers files that set values as pin defaults.
        values = {
            name: pin.value
            for name, pin in graph.block(block.id).inputs.items()
            if pin.value is not None
        }
        new_id = canvas.free_id(block.type, block.id)
        canvas.add_block(block.type, new_id, positions[block.id], values)
        new_ids[block.id] = new_id
    for wire in project.wires:
        canvas.add_wire(
            new_ids[wire.src_block], wire.src_pin, new_ids[wire.dst_block], wire.dst_pin
        )
    canvas.select_blocks(new_ids.values())
    return list(new_ids.values())


class RecentProjects:
    """Most-recently opened or saved project paths, persisted in QSettings."""

    MAX = 10

    def __init__(self, settings: QSettings) -> None:
        self._settings = settings

    def paths(self) -> list[str]:
        raw = self._settings.value("recent/projects", [])
        return [str(path) for path in raw] if isinstance(raw, list) else []

    def add(self, path: str | Path) -> None:
        text = str(path)
        paths = [p for p in self.paths() if p != text]
        paths.insert(0, text)
        self._settings.setValue("recent/projects", paths[: self.MAX])

    def remove(self, path: str | Path) -> None:
        text = str(path)
        paths = [p for p in self.paths() if p != text]
        self._settings.setValue("recent/projects", paths)
