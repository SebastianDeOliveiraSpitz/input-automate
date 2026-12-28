"""Screen capture abstraction: every backend delivers BGR ``Frame`` objects."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np

__all__ = ["CaptureBackend", "CaptureError", "Frame"]


class CaptureError(Exception):
    """Screen capture could not be started or delivered frames."""


@dataclass(frozen=True)
class Frame:
    """One captured screen frame (BGR, like OpenCV expects)."""

    image: np.ndarray
    ts: float

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])


class CaptureBackend(Protocol):
    """A source of screen frames."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def read(self, timeout: float = 10.0) -> Frame:
        """The next frame of a started capture; TimeoutError if none arrives."""
        ...

    def grab(self, timeout: float = 10.0) -> Frame:
        """One frame, starting and stopping the capture around it."""
        ...
