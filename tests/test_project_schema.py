"""Project schema: blocks, pins, wires, documents with YAML/JSON round-trips."""

import pytest

from input_automation.project import (
    Block,
    Pin,
    PinDirection,
    PinDType,
    Project,
    Wire,
    load_project,
    save_project,
)
from input_automation.project.runner import build_graph


def _block(block_id: str, block_type: str) -> Block:
    return Block(
        id=block_id,
        type=block_type,
        pins=[
            Pin(name="IN1", direction=PinDirection.INPUT, dtype=PinDType.BOOL),
            Pin(name="IN2", direction=PinDirection.INPUT, dtype=PinDType.BOOL),
            Pin(name="Q", direction=PinDirection.OUTPUT, dtype=PinDType.BOOL),
        ],
    )


def _project() -> Project:
    return Project(
        name="demo",
        blocks=[
            _block("sensor", "SENSOR"),
            _block("and1", "GATE"),
            _block("out", "SINK"),
        ],
        wires=[
            Wire(src_block="sensor", src_pin="Q", dst_block="and1", dst_pin="IN1"),
            Wire(src_block="and1", src_pin="Q", dst_block="out", dst_pin="IN1"),
        ],
    )


def _same(a: Project, b: Project) -> bool:
    return a.model_dump(mode="json") == b.model_dump(mode="json")


def test_yaml_round_trip(tmp_path) -> None:
    project = _project()
    path = tmp_path / "sub" / "demo.yaml"  # save_project must create parents
    save_project(project, path)
    loaded = load_project(path)
    assert _same(loaded, project)
    text = path.read_text(encoding="utf-8")
    assert "GATE" in text and "and1" in text and "sensor" in text


def test_json_round_trip(tmp_path) -> None:
    project = _project()
    path = tmp_path / "demo.json"
    save_project(project, path)
    assert load_project(path) and _same(load_project(path), project)


def test_empty_project_round_trip(tmp_path) -> None:
    project = Project(name="empty")
    path = tmp_path / "empty.yaml"
    save_project(project, path)
    assert _same(load_project(path), project)


def test_duplicate_block_id_rejected() -> None:
    document = {
        "name": "bad",
        "blocks": [{"id": "x", "type": "AND"}, {"id": "x", "type": "AND"}],
    }
    with pytest.raises(ValueError, match="duplicate block id"):
        Project.model_validate(document)


def test_wire_to_unknown_block_rejected() -> None:
    document = {
        "name": "bad",
        "blocks": [{"id": "a", "type": "AND"}],
        "wires": [
            {"src_block": "a", "src_pin": "Q", "dst_block": "ghost", "dst_pin": "IN1"}
        ],
    }
    with pytest.raises(ValueError, match="unknown block"):
        Project.model_validate(document)


def test_wire_requires_output_to_input() -> None:
    pins = [
        {"name": "IN1", "direction": "input", "dtype": "bool"},
        {"name": "IN2", "direction": "input", "dtype": "bool"},
        {"name": "Q", "direction": "output", "dtype": "bool"},
    ]
    document = {
        "name": "bad",
        "blocks": [
            {"id": "a", "type": "AND", "pins": pins},
            {"id": "b", "type": "AND", "pins": pins},
        ],
        "wires": [{"src_block": "a", "src_pin": "IN1", "dst_block": "b", "dst_pin": "Q"}],
    }
    with pytest.raises(ValueError, match="is an input, not an output"):
        Project.model_validate(document)
    document["wires"] = [{"src_block": "a", "src_pin": "Q", "dst_block": "b", "dst_pin": "Q"}]
    with pytest.raises(ValueError, match="is an output, not an input"):
        Project.model_validate(document)


def test_wire_requires_matching_pin_types() -> None:
    document = {
        "name": "bad",
        "blocks": [
            {
                "id": "a",
                "type": "SENSOR",
                "pins": [{"name": "Q", "direction": "output", "dtype": "int"}],
            },
            {
                "id": "b",
                "type": "AND",
                "pins": [{"name": "IN1", "direction": "input", "dtype": "bool"}],
            },
        ],
        "wires": [{"src_block": "a", "src_pin": "Q", "dst_block": "b", "dst_pin": "IN1"}],
    }
    with pytest.raises(ValueError, match="pin type mismatch"):
        Project.model_validate(document)


def test_duplicate_pin_names_rejected() -> None:
    document = {
        "id": "a",
        "type": "AND",
        "pins": [
            {"name": "IN1", "direction": "input", "dtype": "bool"},
            {"name": "IN1", "direction": "input", "dtype": "bool"},
        ],
    }
    with pytest.raises(ValueError, match="duplicate pin names"):
        Block.model_validate(document)


def test_pin_default_must_match_dtype() -> None:
    with pytest.raises(ValueError, match="is not of type bool"):
        Pin(
            name="EN",
            direction=PinDirection.INPUT,
            dtype=PinDType.BOOL,
            default=1,
        )
    with pytest.raises(ValueError, match="is not of type string"):
        Pin(
            name="MSG",
            direction=PinDirection.INPUT,
            dtype=PinDType.STRING,
            default=7,
        )


def test_detect_format_rejects_unknown_suffix() -> None:
    from input_automation.project.persistence import detect_format

    with pytest.raises(ValueError, match="unsupported project file suffix"):
        detect_format("project.toml")


def _write(tmp_path, text: str):
    path = tmp_path / "project.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_hand_written_file_needs_no_pin_declarations(tmp_path) -> None:
    project = load_project(
        _write(
            tmp_path,
            """
name: short
blocks:
  - { id: key, type: INPUT, pins: [{ name: CODE, default: KEY_Q }] }
  - { id: timer, type: TON, parameters: { PT: 2.0 } }
wires:
  - { src_block: key, src_pin: Q, dst_block: timer, dst_pin: IN }
""",
        )
    )
    graph = build_graph(project)
    assert graph.block("key").input("CODE").value == "KEY_Q"
    assert graph.block("timer").input("PT").value == 2.0


def test_position_round_trip(tmp_path) -> None:
    path = tmp_path / "p.yaml"
    save_project(Project(name="p", blocks=[Block(id="a", type="AND", position=(1.5, -20))]), path)
    assert load_project(path).blocks[0].position == (1.5, -20.0)


def test_broken_yaml_is_a_value_error(tmp_path) -> None:
    with pytest.raises(ValueError, match="invalid YAML"):
        load_project(_write(tmp_path, "name: [unclosed"))


def test_old_file_with_doubly_wired_input_still_loads(tmp_path, caplog) -> None:
    project = load_project(
        _write(
            tmp_path,
            """
name: old
blocks: [{ id: a, type: NOT }, { id: b, type: NOT }, { id: c, type: NOT }]
wires:
  - { src_block: a, src_pin: Q, dst_block: c, dst_pin: IN }
  - { src_block: b, src_pin: Q, dst_block: c, dst_pin: IN }
""",
        )
    )
    assert [wire.src_block for wire in project.wires] == ["b"]
    assert "wired more than once" in caplog.text


def test_failed_save_keeps_the_old_file(tmp_path, monkeypatch) -> None:
    path = tmp_path / "p.yaml"
    save_project(Project(name="old"), path)

    def disk_full(*_args, **_kwargs) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("pathlib.Path.write_text", disk_full)
    with pytest.raises(OSError, match="No space"):
        save_project(Project(name="new"), path)
    assert load_project(path).name == "old"
