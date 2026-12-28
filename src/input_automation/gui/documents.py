"""Conversion between the canvas and project files, and recently used files."""

from __future__ import annotations

import re
from itertools import chain
from pathlib import Path

from PySide6.QtCore import (
    QSettings,
)

from input_automation.gui.canvas import BlockCanvas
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
