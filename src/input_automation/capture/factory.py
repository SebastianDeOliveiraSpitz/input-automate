"""Pick a capture backend by name.

The GStreamer/PipeWire imports are deferred so that commands which never touch
the screen do not pay for them.
"""

from __future__ import annotations

from collections.abc import Sequence

from input_automation.capture.base import CaptureBackend, CaptureError, Frame

__all__ = ["BACKEND_NAMES", "REAL_BACKENDS", "create_backend", "grab_first_frame"]

BACKEND_NAMES = ("mock", "mutter", "portal")
REAL_BACKENDS = ("mutter", "portal")  # GNOME without a dialog first


def create_backend(name: str) -> CaptureBackend:
    """Create the backend ``name``; nothing is started yet."""
    if name == "mock":
        from input_automation.capture.mock import MockCaptureBackend

        return MockCaptureBackend()
    if name in REAL_BACKENDS:
        from input_automation.capture.screencast import ScreencastBackend

        return ScreencastBackend(backend=name)
    raise ValueError(f"unknown capture backend {name!r} (available: {', '.join(BACKEND_NAMES)})")


def grab_first_frame(names: Sequence[str] = REAL_BACKENDS, *, timeout: float = 5.0) -> Frame:
    """One frame from the first backend that works.

    Only real backends are tried by default: silently showing a synthetic
    image where the user expects their screen is worse than an error.
    """
    failures: list[str] = []
    for name in names:
        try:
            return create_backend(name).grab(timeout=timeout)
        except Exception as exc:  # noqa: BLE001 - reported below if all fail
            failures.append(f"{name}: {exc}")
    raise CaptureError("screen capture failed (" + "; ".join(failures) + ")")
