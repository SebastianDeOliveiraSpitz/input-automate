"""Project persistence: YAML/JSON round-trip for :class:`Project` documents."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import yaml

from input_automation.project.document import Project

logger = logging.getLogger(__name__)

_FORMATS: dict[str, str] = {".yaml": "yaml", ".yml": "yaml", ".json": "json"}


def detect_format(path: str | Path) -> str:
    """Return ``"yaml"`` or ``"json"`` for a project file path; raise on others."""

    suffix = Path(path).suffix.lower()
    if suffix not in _FORMATS:
        raise ValueError(
            f"unsupported project file suffix {suffix!r} "
            f"(expected one of {sorted(_FORMATS)})"
        )
    return _FORMATS[suffix]


def dump_project(project: Project, fmt: str = "yaml") -> str:
    """``project`` as YAML or JSON text."""

    data = project.model_dump(mode="json", exclude_none=True)
    if fmt == "json":
        return json.dumps(data, indent=2) + "\n"
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def save_project(project: Project, path: str | Path) -> None:
    """Serialize ``project`` to YAML (default) or JSON at ``path``."""

    path = Path(path)
    text = dump_project(project, detect_format(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace in one step so a crash or full disk cannot truncate the old file.
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _complete_pins(data: dict[str, Any]) -> None:
    """Fill in what the block type already defines about its pins.

    Lets hand-written files list just the pins they set a value for (or none
    at all). Unknown block types are left alone and fail validation later.
    """
    # Imported here: the engine itself builds on the schema's pin types.
    from input_automation.engine import default_registry

    blocks = data.get("blocks")
    for block in blocks if isinstance(blocks, list) else []:
        if not isinstance(block, dict) or not default_registry.has(str(block.get("type"))):
            continue
        block_class = default_registry.get(str(block["type"]))
        pins = block.setdefault("pins", [])
        if not isinstance(pins, list):
            continue
        listed = {pin.get("name"): pin for pin in pins if isinstance(pin, dict)}
        for template in (*block_class.input_pins, *block_class.output_pins):
            pin = listed.get(template.name)
            if pin is None:
                pin = {"name": template.name}
                pins.append(pin)
            pin.setdefault("direction", template.direction.value)
            pin.setdefault("dtype", template.dtype.value)


def _drop_overridden_wires(project: Project, source: str) -> Project:
    """Keep one wire per input pin.

    Files from version 0.1 may contain several; the last one used to win.
    """
    by_input = {(wire.dst_block, wire.dst_pin): wire for wire in project.wires}
    if len(by_input) == len(project.wires):
        return project
    logger.warning(
        "%s: ignoring %d wire(s) to inputs that are wired more than once",
        source,
        len(project.wires) - len(by_input),
    )
    return project.model_copy(update={"wires": list(by_input.values())})


def load_project(path: str | Path) -> Project:
    """Load and validate a project document from YAML or JSON.

    Raise :class:`ValueError` for anything wrong with the content.
    """

    path = Path(path)
    fmt = detect_format(path)
    return parse_project(path.read_text(encoding="utf-8"), fmt, source=str(path))


def parse_project(text: str, fmt: str = "yaml", *, source: str = "text") -> Project:
    """Like :func:`load_project` for text; ``source`` is named in errors."""

    try:
        data: object = json.loads(text) if fmt == "json" else yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"{source}: invalid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{source}: project file must contain a mapping/object")
    _complete_pins(data)
    return _drop_overridden_wires(Project.model_validate(data), source)
