"""The example projects and those in the README must work as described."""

import re
from pathlib import Path

import pytest
from evdev import ecodes

from input_automation.engine.scan import ScanExecutor
from input_automation.io.mock import MockEvdevInputProvider, MockUinputOutputProvider
from input_automation.project import load_project
from input_automation.project.runner import check_project

ROOT = Path(__file__).parent.parent
SNIPPETS = re.findall(r"```yaml\n(.*?)```", (ROOT / "README.md").read_text(), re.DOTALL)


@pytest.mark.parametrize("path", sorted((ROOT / "examples").glob("*.yaml")), ids=lambda p: p.name)
def test_example_can_run(path: Path) -> None:
    check_project(load_project(path))


@pytest.mark.parametrize("index", range(len(SNIPPETS)))
def test_readme_project_can_run(index: int, tmp_path: Path) -> None:
    path = tmp_path / "snippet.yaml"
    path.write_text(SNIPPETS[index])
    check_project(load_project(path))


def test_volume_example_taps_three_times() -> None:
    inputs, outputs = MockEvdevInputProvider(), MockUinputOutputProvider()
    graph = check_project(load_project(ROOT / "examples" / "volume-down.yaml"))
    executor = ScanExecutor(graph, read_inputs=inputs, write_outputs=outputs)
    inputs.press("keyboard", ecodes.KEY_F10)
    for _ in range(100):
        executor.run_once(0.02)
    values = [value for (_type, code), value, _syn in outputs.events]
    assert values.count(1) == 3
    assert values[-1] == 0
