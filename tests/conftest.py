"""Shared test setup: no windows, and never touch the user's real config."""

from __future__ import annotations

import os
import tempfile

import pytest

# Set before any Qt or input_automation import: the GUI derives its config
# directory from HOME at import time.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["HOME"] = tempfile.mkdtemp(prefix="input-automation-tests-")


@pytest.fixture(autouse=True)
def discard_unsaved_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Closing a window with changes must not wait for an answer nobody gives."""
    from PySide6.QtWidgets import QMessageBox

    from input_automation.gui.window import CanvasWindow

    monkeypatch.setattr(
        CanvasWindow, "_ask_unsaved", lambda _self: QMessageBox.StandardButton.Discard
    )
