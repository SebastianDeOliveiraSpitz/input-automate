"""Turn a GStreamer pipeline into BGR numpy frames.

The pipeline must end in an ``appsink`` named ``sink``. Any source works, which
is how the tests run it without a compositor (``videotestsrc``).
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import numpy as np

from input_automation.capture.base import CaptureError, Frame

logger = logging.getLogger(__name__)

__all__ = ["GStreamerFrameSource", "build_pipeline", "ensure_gst"]

ERROR_POLL_S = 0.2


def ensure_gst() -> Any:
    """Import and initialize GStreamer (idempotent)."""
    import gi

    gi.require_version("Gst", "1.0")
    from gi.repository import Gst

    if not Gst.is_initialized():
        Gst.init(None)
    return Gst


def build_pipeline(description: str) -> Any:
    """Parse a pipeline description that contains ``name=sink``."""
    pipeline = ensure_gst().parse_launch(description)
    if pipeline.get_by_name("sink") is None:
        raise ValueError("pipeline description must contain 'name=sink' appsink")
    return pipeline


class GStreamerFrameSource:
    """Hands out the newest frame of a pipeline; older unread ones are dropped."""

    def __init__(self, pipeline: Any) -> None:
        self._gst = ensure_gst()
        self._pipeline = pipeline
        self._sink = pipeline.get_by_name("sink")
        self._ready = threading.Condition()
        self._frame: Frame | None = None
        self._running = False

    def start(self) -> None:
        if self._running:
            raise RuntimeError("frame source already running")
        self._running = True
        self._sink.set_property("emit-signals", True)
        self._sink.connect("new-sample", self._on_new_sample)
        self._pipeline.set_state(self._gst.State.PLAYING)

    def stop(self) -> None:
        self._running = False
        self._pipeline.set_state(self._gst.State.NULL)
        with self._ready:
            self._frame = None

    def read_frame(self, timeout: float = 10.0) -> Frame:
        """The next unread frame; TimeoutError if none arrives in time."""
        deadline = time.monotonic() + timeout
        while True:
            with self._ready:
                remaining = deadline - time.monotonic()
                self._ready.wait_for(
                    lambda: self._frame is not None, max(0.0, min(ERROR_POLL_S, remaining))
                )
                frame, self._frame = self._frame, None
            if frame is not None:
                return frame
            self._raise_pipeline_error()
            if remaining <= 0:
                raise TimeoutError(f"no frame within {timeout}s")

    # -- internals -----------------------------------------------------------

    def _raise_pipeline_error(self) -> None:
        # Polled instead of using a bus signal watch: that needs a running GLib
        # main loop, which neither the CLI nor a worker thread has.
        message = self._pipeline.get_bus().pop_filtered(self._gst.MessageType.ERROR)
        if message is not None:
            error, debug = message.parse_error()
            logger.debug("pipeline error details: %s", debug)
            raise CaptureError(f"capture pipeline failed: {error.message}")

    def _on_new_sample(self, sink: Any) -> Any:
        sample = sink.emit("pull-sample")
        if sample is None:
            return self._gst.FlowReturn.EOS
        try:
            frame = self._sample_to_frame(sample)
        except Exception:
            logger.exception("failed to convert a captured frame")
            return self._gst.FlowReturn.ERROR
        with self._ready:
            self._frame = frame
            self._ready.notify_all()
        return self._gst.FlowReturn.OK

    def _sample_to_frame(self, sample: Any) -> Frame:
        structure = sample.get_caps().get_structure(0)
        height = int(structure.get_value("height"))
        width = int(structure.get_value("width"))
        buffer = sample.get_buffer()
        ok, info = buffer.map(self._gst.MapFlags.READ)
        if not ok:
            raise RuntimeError("could not map GStreamer buffer")
        try:
            # Rows are padded to a multiple of 4 bytes, so the row length in
            # memory is not always width * 3.
            stride = len(info.data) // height
            rows = np.frombuffer(info.data, dtype=np.uint8, count=stride * height)
            image = rows.reshape(height, stride)[:, : width * 3].reshape(height, width, 3).copy()
        finally:
            buffer.unmap(info)
        return Frame(image=image, ts=time.monotonic())
