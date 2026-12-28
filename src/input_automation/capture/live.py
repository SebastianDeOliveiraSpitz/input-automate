"""Keep the newest screen frame available without making anyone wait for it."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from input_automation.capture.base import CaptureBackend, CaptureError, Frame
from input_automation.capture.factory import REAL_BACKENDS, create_backend

logger = logging.getLogger(__name__)

__all__ = ["LiveCapture", "start_first_backend"]

STOP_TIMEOUT_S = 2.0


def start_first_backend(names: tuple[str, ...] = REAL_BACKENDS) -> CaptureBackend:
    """Start the first capture backend that works on this desktop."""
    failures: list[str] = []
    for name in names:
        try:
            backend = create_backend(name)
            backend.start()
        except Exception as exc:  # noqa: BLE001 - reported below if all fail
            failures.append(f"{name}: {exc}")
            continue
        return backend
    raise CaptureError("screen capture is not available (" + "; ".join(failures) + ")")


class LiveCapture:
    """Runs a capture backend on its own thread and remembers the latest frame.

    The capture starts with the first :meth:`grab`, so nothing is recorded (and
    the desktop shows no sharing indicator) unless somebody wants a frame. It
    includes starting the backend: the portal may show a dialog first.
    """

    def __init__(self, start_backend: Callable[[], CaptureBackend] = start_first_backend) -> None:
        self._start_backend = start_backend
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._frame: Frame | None = None
        self._error: str | None = None

    @property
    def error(self) -> str | None:
        """Why there are no (more) frames, or ``None`` while all is well."""
        return self._error

    def grab(self, timeout: float = 0.0) -> Frame:
        """The latest frame, immediately. Raise :class:`CaptureError` if there is none."""
        del timeout  # part of the backend interface; this never waits
        if self._thread is None:
            self._stopping = threading.Event()
            self._error = None
            self._thread = threading.Thread(
                target=self._run, args=(self._stopping,), name="screen-capture", daemon=True
            )
            self._thread.start()
        if self._error is not None:
            raise CaptureError(self._error)
        frame = self._frame
        if frame is None:
            raise CaptureError("no frame captured yet")
        return frame

    def stop(self) -> None:
        """End the capture; the next :meth:`grab` starts a new one."""
        thread, self._thread = self._thread, None
        self._stopping.set()
        if thread is not None:
            # An unanswered share dialog can hold the thread up; it then ends
            # the session by itself as soon as the dialog is gone.
            thread.join(STOP_TIMEOUT_S)
        self._frame = None

    def _run(self, stopping: threading.Event) -> None:
        try:
            backend = self._start_backend()
        except Exception as exc:  # noqa: BLE001 - reported through grab()
            self._fail(stopping, exc)
            return
        try:
            while not stopping.is_set():
                try:
                    frame = backend.read(timeout=0.5)
                except TimeoutError:
                    continue  # nothing changed on screen; the last frame is current
                if not stopping.is_set():
                    self._frame = frame
        except Exception as exc:  # noqa: BLE001 - reported through grab()
            self._fail(stopping, exc)
        finally:
            backend.stop()

    def _fail(self, stopping: threading.Event, exc: Exception) -> None:
        if not stopping.is_set():
            logger.warning("screen capture stopped: %s", exc)
            self._error = str(exc)
