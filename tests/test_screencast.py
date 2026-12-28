"""Tests for the screencast backend orchestration (fake session + pipeline)."""

from typing import Any

import numpy as np
import pytest

from input_automation.capture.base import Frame
from input_automation.capture.screencast import (
    CaptureError,
    ScreencastBackend,
    ScreencastSession,
    mutter_session,
)


class FakeFrameSource:
    """Fake GStreamerFrameSource yielding a fixed image list."""

    def __init__(self, node_id: int, images: list[np.ndarray]) -> None:
        self.node_id = node_id
        self.images = images
        self.started = False
        self.stopped = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def read_frame(self, timeout: float = 10.0) -> Frame:
        if not self.images:
            raise TimeoutError("no frames")
        image = self.images.pop(0)
        return Frame(image=image, ts=0.0)


def _fake_pipeline(images: list[np.ndarray]) -> Any:
    sources: list[FakeFrameSource] = []

    def factory(node_id: int) -> FakeFrameSource:
        source = FakeFrameSource(node_id, images)
        sources.append(source)
        return source

    return factory, sources


class TestScreencastBackend:
    def test_unknown_backend_rejected(self) -> None:
        with pytest.raises(ValueError, match="unknown screencast backend"):
            ScreencastBackend(backend="vnc")

    def test_lifecycle_and_frames(self) -> None:
        image = np.zeros((16, 32, 3), dtype=np.uint8)
        factory, sources = _fake_pipeline([image, image])
        backend = ScreencastBackend(
            session_factory=lambda: ScreencastSession(42), pipeline_factory=factory
        )
        with backend as cap:
            frames = [cap.read(), cap.read()]

        assert len(sources) == 1
        assert sources[0].node_id == 42
        assert sources[0].started and sources[0].stopped  # context exit stops it
        assert frames[0].image.shape == (16, 32, 3)

    def test_grab_starts_and_stops(self) -> None:
        image = np.full((8, 8, 3), 9, dtype=np.uint8)
        factory, sources = _fake_pipeline([image])
        backend = ScreencastBackend(
            session_factory=lambda: ScreencastSession(7), pipeline_factory=factory
        )
        frame = backend.grab(timeout=2.0)

        assert frame.image[0, 0, 0] == 9
        assert sources[0].started and sources[0].stopped

    def test_not_started_raises(self) -> None:
        factory, _ = _fake_pipeline([])
        backend = ScreencastBackend(
            session_factory=lambda: ScreencastSession(1), pipeline_factory=factory
        )
        with pytest.raises(RuntimeError, match="not started"):
            backend.read()

    def test_double_start_raises(self) -> None:
        factory, _ = _fake_pipeline([])
        backend = ScreencastBackend(
            session_factory=lambda: ScreencastSession(1), pipeline_factory=factory
        )
        backend.start()
        try:
            with pytest.raises(RuntimeError, match="already running"):
                backend.start()
        finally:
            backend.stop()

    def test_session_failure_raises_capture_error(self) -> None:
        def fail() -> ScreencastSession:
            raise CaptureError("no session bus")

        factory, _ = _fake_pipeline([])
        backend = ScreencastBackend(session_factory=fail, pipeline_factory=factory)
        with pytest.raises(CaptureError, match="no session bus"):
            backend.grab(timeout=1.0)


def test_compositor_session_is_always_closed() -> None:
    """Otherwise GNOME keeps showing the screen sharing indicator."""
    closed: list[str] = []

    class BrokenSource(FakeFrameSource):
        def start(self) -> None:
            raise CaptureError("pipeline broken")

    session = ScreencastSession(1, lambda: closed.append("closed"))
    factory, _ = _fake_pipeline([np.zeros((8, 8, 3), dtype=np.uint8)])
    ScreencastBackend(session_factory=lambda: session, pipeline_factory=factory).grab()
    assert closed == ["closed"]
    broken: Any = lambda node_id: BrokenSource(node_id, [])  # noqa: E731
    with pytest.raises(CaptureError, match="pipeline broken"):
        ScreencastBackend(session_factory=lambda: session, pipeline_factory=broken).start()
    assert closed == ["closed", "closed"]


def test_mutter_session_error_is_wrapped(monkeypatch: pytest.MonkeyPatch) -> None:
    import input_automation.capture.screencast as sc

    class FailingBus:
        def call_sync(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("no such bus")

    monkeypatch.setattr(sc, "_session_bus", lambda: FailingBus())
    with pytest.raises(CaptureError, match="CreateSession failed"):
        mutter_session()
