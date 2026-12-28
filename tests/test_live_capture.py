"""The background screen capture."""

import time

import numpy as np
import pytest

from input_automation.capture.base import CaptureError, Frame
from input_automation.capture.live import LiveCapture
from input_automation.capture.mock import MockCaptureBackend
from input_automation.engine import ScanExecutor, WireGraph, default_registry
from input_automation.io.capture import CaptureInputProvider


def _started(backend: MockCaptureBackend) -> MockCaptureBackend:
    backend.start()
    return backend


def _wait_for_frame(live: LiveCapture) -> Frame:
    for _ in range(300):
        try:
            return live.grab()
        except CaptureError:
            time.sleep(0.01)
    raise AssertionError("no frame arrived")


def test_static_screen_keeps_the_last_frame() -> None:
    """Compositors only send frames when something changes."""

    class OneFrame(MockCaptureBackend):
        def read(self, timeout: float = 10.0) -> Frame:
            if self.frame_count:
                time.sleep(0.01)
                raise TimeoutError
            return super().read(timeout)

    live = LiveCapture(lambda: _started(OneFrame()))
    try:
        frame = _wait_for_frame(live)
        time.sleep(0.05)
        assert live.grab() is frame
    finally:
        live.stop()


def test_failure_is_kept_as_error() -> None:
    def no_desktop() -> MockCaptureBackend:
        raise CaptureError("no desktop")

    provider = CaptureInputProvider(backend=LiveCapture(no_desktop))
    graph = WireGraph()
    graph.add_block(default_registry.create("CAPTURE", "c"))
    executor = ScanExecutor(graph, read_inputs=provider)
    for _ in range(300):
        executor.run_once()
        if provider.problems:
            break
        time.sleep(0.01)
    assert provider.problems == ["no desktop"]
    assert graph.block("c").output("Q").value is False
    provider.close()


def test_stop_ends_the_backend_and_allows_a_restart() -> None:
    backends: list[MockCaptureBackend] = []

    def start() -> MockCaptureBackend:
        backends.append(_started(MockCaptureBackend(lambda _t: np.zeros((2, 2, 3), np.uint8))))
        return backends[-1]

    live = LiveCapture(start)
    for _ in range(2):
        _wait_for_frame(live)
        live.stop()
    assert len(backends) == 2
    with pytest.raises(RuntimeError, match="not started"):
        backends[-1].read()


def test_no_capture_without_a_block_that_needs_it() -> None:
    def unexpected() -> MockCaptureBackend:
        raise AssertionError("must not start")

    live = LiveCapture(unexpected)
    graph = WireGraph()
    graph.add_block(default_registry.create("NOT", "n"))
    ScanExecutor(graph, read_inputs=CaptureInputProvider(backend=live)).run_once()
    assert live._thread is None
