"""Shared test setup: no windows, and never touch the user's real config."""

from __future__ import annotations

import os
import tempfile

# Set before any Qt or input_automation import: the GUI derives its config
# directory from HOME at import time.
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["HOME"] = tempfile.mkdtemp(prefix="input-automation-tests-")
