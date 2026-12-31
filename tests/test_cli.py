"""Tests for the CLI stub."""

import pytest
from typer.testing import CliRunner

from input_automation import __version__
from input_automation.cli import app

runner = CliRunner()


def test_version_flag() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"input-automation {__version__}" in result.output


@pytest.mark.parametrize(
    ("args", "opened"),
    [([], [None]), (["gui"], [None]), (["project", "--help"], []), (["--version"], [])],
)
def test_gui_opens_by_default(
    monkeypatch: pytest.MonkeyPatch, args: list[str], opened: list[None]
) -> None:
    calls: list[object] = []
    monkeypatch.setattr("input_automation.gui.window.run", calls.append)
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert calls == opened
