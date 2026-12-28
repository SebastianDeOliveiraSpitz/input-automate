"""Capture the monitor through the Wayland compositor.

Two ways to obtain a PipeWire stream of the screen:

- ``mutter``: GNOME's own ``org.gnome.Mutter.ScreenCast``; no dialog, but only
  for programs inside the running GNOME session.
- ``portal``: ``org.freedesktop.portal.ScreenCast``; works on other
  compositors too and shows the desktop's share dialog.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from input_automation.capture.base import CaptureError, Frame
from input_automation.capture.gstsource import (
    GStreamerFrameSource,
    build_pipeline,
    ensure_gst,
)

logger = logging.getLogger(__name__)

__all__ = ["ScreencastBackend", "ScreencastSession", "mutter_session", "portal_session"]

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_IFACE = "org.freedesktop.portal.ScreenCast"
MUTTER_BUS = "org.gnome.Mutter.ScreenCast"
MUTTER_PATH = "/org/gnome/Mutter/ScreenCast"
CALL_TIMEOUT_MS = 10_000
SIGNAL_TIMEOUT_S = 10.0
DIALOG_TIMEOUT_S = 120.0  # the user has to answer the share dialog


@dataclass
class ScreencastSession:
    """A running compositor session and how to end it."""

    node_id: int
    close: Callable[[], None] = lambda: None


SessionFactory = Callable[[], ScreencastSession]
PipelineFactory = Callable[[int], GStreamerFrameSource]


def _glib() -> Any:
    import gi

    gi.require_version("GLib", "2.0")
    from gi.repository import GLib

    return GLib


def _session_bus() -> Any:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio

    try:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as exc:
        raise CaptureError(f"no session D-Bus available ({exc}); is a desktop running?") from exc


class _Bus:
    """D-Bus calls and signal waiting on a private GLib context.

    Qt's event loop owns GLib's default context while the GUI runs, so signals
    would never be delivered there. The compositor also ties a session to the
    connection: it ends as soon as the connection object is garbage collected,
    which is why sessions keep a reference to this object.
    """

    def __init__(self, bus_name: str) -> None:
        self._name = bus_name
        self._glib = _glib()
        self._context = self._glib.MainContext.new()
        self._bus = _session_bus()

    @property
    def unique_name(self) -> str:
        return str(self._bus.get_unique_name())

    def variant(self, signature: str, value: Any) -> Any:
        return self._glib.Variant(signature, value)

    def call(self, path: str, iface: str, method: str, args: Any = None) -> tuple[Any, ...]:
        try:
            reply = self._bus.call_sync(
                self._name, path, iface, method, args, None, 0, CALL_TIMEOUT_MS, None
            )
        except Exception as exc:
            raise CaptureError(f"{iface}.{method} failed: {exc}") from exc
        return tuple(reply.unpack()) if reply is not None else ()

    def wait_signal(
        self, path: str, iface: str, signal: str, trigger: Callable[[], Any], timeout_s: float
    ) -> tuple[Any, ...]:
        """Subscribe, run ``trigger``, then wait for the signal it causes."""
        received: list[tuple[Any, ...]] = []

        def on_signal(*args: Any) -> None:
            received.append(tuple(args[5].unpack()))

        self._context.push_thread_default()
        try:
            subscription = self._bus.signal_subscribe(
                self._name, iface, signal, path, None, 0, on_signal
            )
            # Wakes the blocking iteration below so that the deadline is seen.
            ticker = self._glib.timeout_source_new(100)
            ticker.set_callback(lambda *_args: True)
            ticker.attach(self._context)
            try:
                trigger()
                deadline = time.monotonic() + timeout_s
                while not received:
                    if time.monotonic() > deadline:
                        raise CaptureError(f"timed out waiting for {iface}.{signal}")
                    self._context.iteration(True)
            finally:
                ticker.destroy()
                self._bus.signal_unsubscribe(subscription)
        finally:
            self._context.pop_thread_default()
        return received[0]


def _in_worker(flow: SessionFactory) -> ScreencastSession:
    """Run ``flow`` on its own thread, where it may push a thread-default context."""
    result: list[ScreencastSession] = []
    errors: list[Exception] = []

    def run() -> None:
        try:
            result.append(flow())
        except Exception as exc:  # noqa: BLE001 - re-raised on the calling thread
            errors.append(exc)

    thread = threading.Thread(target=run, name="screencast-session", daemon=True)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]
    return result[0]


def mutter_session() -> ScreencastSession:
    """Record the primary monitor through GNOME's Mutter."""

    def flow() -> ScreencastSession:
        bus = _Bus(MUTTER_BUS)
        session = f"{MUTTER_BUS}.Session"
        stream = f"{MUTTER_BUS}.Stream"
        (session_path,) = bus.call(
            MUTTER_PATH, MUTTER_BUS, "CreateSession", bus.variant("(a{sv})", ({},))
        )

        def close() -> None:
            bus.call(session_path, session, "Stop")

        # Order matters: a stream recorded before Session.Start is started
        # implicitly and never announces its PipeWire node.
        bus.call(session_path, session, "Start")
        try:
            (stream_path,) = bus.call(
                session_path, session, "RecordMonitor", bus.variant("(sa{sv})", ("", {}))
            )
            (node_id,) = bus.wait_signal(
                stream_path,
                stream,
                "PipeWireStreamAdded",
                lambda: bus.call(stream_path, stream, "Start"),
                SIGNAL_TIMEOUT_S,
            )
        except BaseException:
            close()
            raise
        return ScreencastSession(int(node_id), close)

    return _in_worker(flow)


def portal_session() -> ScreencastSession:
    """Record a monitor the user picks in the desktop's share dialog."""

    def flow() -> ScreencastSession:
        bus = _Bus(PORTAL_BUS)
        sender = bus.unique_name.lstrip(":").replace(".", "_")

        def request(
            method: str, signature: str, args: tuple[Any, ...], options: dict[str, Any]
        ) -> dict[str, Any]:
            # The request path is predictable, so the subscription can exist
            # before the call and the response cannot be missed.
            token = f"ia{uuid.uuid4().hex}"
            path = f"{PORTAL_PATH}/request/{sender}/{token}"
            options = {**options, "handle_token": bus.variant("s", token)}
            code, response = bus.wait_signal(
                path,
                "org.freedesktop.portal.Request",
                "Response",
                lambda: bus.call(
                    PORTAL_PATH, PORTAL_IFACE, method, bus.variant(signature, (*args, options))
                ),
                DIALOG_TIMEOUT_S,
            )
            if code != 0:
                raise CaptureError(f"screen sharing was declined ({method}, code {code})")
            return dict(response)

        created = request(
            "CreateSession",
            "(a{sv})",
            (),
            {"session_handle_token": bus.variant("s", f"ia{uuid.uuid4().hex}")},
        )
        session_path = str(created["session_handle"])

        def close() -> None:
            bus.call(session_path, "org.freedesktop.portal.Session", "Close")

        try:
            monitor = {"types": bus.variant("u", 1), "multiple": bus.variant("b", False)}
            request("SelectSources", "(oa{sv})", (session_path,), monitor)
            streams = request("Start", "(osa{sv})", (session_path, ""), {}).get("streams")
            if not streams:
                raise CaptureError("the desktop returned no screen stream")
        except BaseException:
            close()
            raise
        return ScreencastSession(int(streams[0][0]), close)

    return _in_worker(flow)


def _pipewire_source(node_id: int) -> GStreamerFrameSource:
    return GStreamerFrameSource(
        build_pipeline(
            f"pipewiresrc path={node_id} ! videoconvert ! video/x-raw,format=BGR ! "
            "appsink name=sink max-buffers=1 drop=true sync=false"
        )
    )


_SESSIONS: dict[str, SessionFactory] = {"mutter": mutter_session, "portal": portal_session}


class ScreencastBackend:
    """Continuous monitor capture; frames arrive only when the screen changes."""

    def __init__(
        self,
        *,
        backend: str = "mutter",
        session_factory: SessionFactory | None = None,
        pipeline_factory: PipelineFactory = _pipewire_source,
    ) -> None:
        if backend not in _SESSIONS:
            raise ValueError(f"unknown screencast backend {backend!r}")
        self._session_factory = session_factory or _SESSIONS[backend]
        self._pipeline_factory = pipeline_factory
        self._session: ScreencastSession | None = None
        self._source: GStreamerFrameSource | None = None

    def start(self) -> None:
        if self._session is not None:
            raise RuntimeError("capture backend already running")
        ensure_gst()
        self._session = self._session_factory()
        try:
            self._source = self._pipeline_factory(self._session.node_id)
            self._source.start()
        except BaseException:
            self.stop()
            raise

    def stop(self) -> None:
        """Stop the pipeline and end the session (removes GNOME's indicator)."""
        source, self._source = self._source, None
        session, self._session = self._session, None
        try:
            if source is not None:
                source.stop()
        finally:
            if session is not None:
                try:
                    session.close()
                except CaptureError as exc:
                    logger.debug("closing the screencast session: %s", exc)

    def read(self, timeout: float = 10.0) -> Frame:
        """The next frame of a started capture."""
        if self._source is None:
            raise RuntimeError("capture backend not started")
        return self._source.read_frame(timeout)

    def grab(self, timeout: float = 10.0) -> Frame:
        """One frame; starts and stops the capture around it."""
        self.start()
        try:
            return self.read(timeout)
        finally:
            self.stop()

    def __enter__(self) -> ScreencastBackend:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
