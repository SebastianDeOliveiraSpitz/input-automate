"""Capture input provider: measure screen regions into capture blocks (T9).

Pass an instance as ``read_inputs`` to
:class:`input_automation.engine.ScanExecutor`; each cycle it measures the
latest screen frame for every ``CAPTURE``, ``PIXEL_COLOR`` and
``REGION_COMPARE`` block. One frame is shared by all of them.

The backend is injectable, so tests run with synthetic frames. By default it is
:class:`input_automation.capture.live.LiveCapture`, which records the screen in
the background and only starts when a graph has a block that needs it. A
backend failure or a malformed region/color spec yields ``VALUE=0, Q=False``
and never aborts a scan cycle.
"""

from __future__ import annotations

import contextlib
import logging
import os
from functools import lru_cache
from itertools import chain
from typing import Protocol

import cv2
import numpy as np

from input_automation.capture.base import Frame
from input_automation.capture.live import LiveCapture
from input_automation.engine.block import Block
from input_automation.engine.wires import WireGraph
from input_automation.vision.primitives import (
    bar_fill_fraction,
    color_fraction,
    region_crop,
    template_match,
)

logger = logging.getLogger(__name__)

__all__ = ["CaptureInputProvider"]


class _FrameSource(Protocol):
    """The capture backend surface the provider needs: one frame per grab."""

    def grab(self, timeout: float = 10.0) -> Frame: ...


def _parse_region(spec: str) -> tuple[int, int, int, int] | None:
    """Parse ``"x,y,w,h"``; return ``None`` when malformed or degenerate."""
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 4:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    x, y, w, h = numbers
    if x < 0 or y < 0 or w <= 0 or h <= 0:
        return None
    return x, y, w, h


def _parse_color(spec: str) -> tuple[int, int, int] | None:
    """Parse ``"b,g,r"`` into a BGR triple; ``None`` when malformed."""
    parts = [part.strip() for part in spec.split(",")]
    if len(parts) != 3:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None
    b, g, r = numbers
    if not all(0 <= channel <= 255 for channel in (b, g, r)):
        return None
    return b, g, r


def _color_bounds(block: Block) -> tuple[tuple[int, int, int], tuple[int, int, int]] | None:
    """Inclusive BGR range of ``COLOR`` +/- ``TOLERANCE``; ``None`` when malformed."""
    color = _parse_color(str(block.input("COLOR").value or ""))
    if color is None:
        return None
    tolerance = _as_int(block.input("TOLERANCE").value, 40)
    b, g, r = color
    return (
        (max(0, b - tolerance), max(0, g - tolerance), max(0, r - tolerance)),
        (min(255, b + tolerance), min(255, g + tolerance), min(255, r + tolerance)),
    )


def _as_float(value: object, default: float) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return default


def _as_int(value: object, default: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return default


@lru_cache(maxsize=32)
def _read_image(path: str, mtime_ns: int) -> np.ndarray | None:
    """Decode an image once; ``mtime_ns`` makes a changed file load again."""
    del mtime_ns
    return cv2.imread(path, cv2.IMREAD_COLOR)


def _match_image(block: Block, pin: str, region: np.ndarray) -> float:
    """Best match of the image file named by ``pin`` within ``region`` (0..1)."""
    path = os.path.expanduser(str(block.input(pin).value or ""))
    if not path:
        logger.debug("%s: no %s path", block.id, pin)
        return 0.0
    try:
        template = _read_image(path, os.stat(path).st_mtime_ns)
    except OSError:
        logger.debug("%s: %s file not readable: %s", block.id, pin, path)
        return 0.0
    if template is None:
        logger.debug("%s: could not decode %s image: %s", block.id, pin, path)
        return 0.0
    return float(template_match(region, template).score)  # ValueError if larger than region


class CaptureInputProvider:
    """Grab one frame per cycle and drive capture/pixel-compare block output pins.

    Handles ``CAPTURE`` blocks (region color/threshold/template/bar
    measurement), ``PIXEL_COLOR`` blocks (single-pixel color match) and
    ``REGION_COMPARE`` blocks (frame-to-frame or image-to-region comparison).
    One frame is grabbed per cycle and shared by every capture block in the
    graph; :attr:`_previous_image` is kept between cycles so ``diff`` and
    ``shape`` modes can compare against the previous frame.
    """

    # Block type names this provider manages; all of them consume captured frames.
    MANAGED_TYPES = frozenset({"CAPTURE", "PIXEL_COLOR", "REGION_COMPARE"})

    def __init__(self, *, backend: _FrameSource | None = None) -> None:
        self._backend = backend or LiveCapture()
        self._previous_image: np.ndarray | None = None

    @property
    def problems(self) -> list[str]:
        """Human-readable reasons why the screen cannot be seen."""
        error = getattr(self._backend, "error", None)
        return [str(error)] if error else []

    def close(self) -> None:
        """Stop capturing."""
        self._previous_image = None
        stop = getattr(self._backend, "stop", None)
        if callable(stop):
            with contextlib.suppress(Exception):
                stop()

    def __call__(self, graph: WireGraph) -> None:
        """Grab one frame per cycle and drive every managed block's output pins."""
        capture_blocks: list[Block] = []
        pixel_blocks: list[Block] = []
        compare_blocks: list[Block] = []
        for block_id in graph.blocks():
            block = graph.block(block_id)
            type_name = getattr(block, "type_name", None)
            if type_name == "CAPTURE":
                capture_blocks.append(block)
            elif type_name == "PIXEL_COLOR":
                pixel_blocks.append(block)
            elif type_name == "REGION_COMPARE":
                compare_blocks.append(block)
        if not (capture_blocks or pixel_blocks or compare_blocks):
            return
        frame = self._grab_frame()
        if frame is None:
            for block in chain(capture_blocks, pixel_blocks, compare_blocks):
                if block.type_name == "CAPTURE":
                    self._write_safe(block)
                elif block.type_name == "PIXEL_COLOR":
                    self._write_safe_pixel(block)
                else:
                    self._write_safe_compare(block)
            return
        image = frame.image
        previous = self._previous_image
        self._previous_image = image
        for block in capture_blocks:
            self._measure_block(block, image)
        for block in pixel_blocks:
            self._measure_pixel_block(block, image)
        for block in compare_blocks:
            self._measure_compare_block(block, image, previous)

    @staticmethod
    def _write_safe_pixel(block: Block) -> None:
        block.output("VALUE").set(0)
        block.output("Q").set(False)

    @staticmethod
    def _write_safe_compare(block: Block) -> None:
        block.output("VALUE").set(0.0)
        block.output("Q").set(False)

    def _measure_pixel_block(self, block: Block, image: np.ndarray) -> None:
        """Sample one pixel and compare its BGR to COLOR within TOLERANCE."""
        x = _as_int(block.input("X").value, 0)
        y = _as_int(block.input("Y").value, 0)
        color = _parse_color(str(block.input("COLOR").value or "0,0,0"))
        tolerance = _as_int(block.input("TOLERANCE").value, 40)
        frame_h, frame_w = image.shape[0], image.shape[1]
        if color is None or not (0 <= x < frame_w and 0 <= y < frame_h):
            logger.debug(
                "pixel %s: out-of-bounds pixel (%s, %s) or bad COLOR spec",
                block.id,
                x,
                y,
            )
            self._write_safe_pixel(block)
            return
        pixel = image[y, x]
        matched = all(
            abs(int(pixel[channel]) - target) <= tolerance
            for channel, target in enumerate(color)
        )
        block.output("VALUE").set(1 if matched else 0)
        block.output("Q").set(bool(matched))

    def _measure_compare_block(
        self, block: Block, image: np.ndarray, previous: np.ndarray | None
    ) -> None:
        """Compare a region across frames or against a reference image."""
        mode = str(block.input("MODE").value or "diff")
        tolerance = _as_float(block.input("TOLERANCE").value, 0.1)
        spec = str(block.input("REGION").value or "")
        coords = None if spec == "" else _parse_region(spec)
        if coords is None and spec != "":
            logger.debug("compare %s: malformed REGION spec %r", block.id, spec)
            self._write_safe_compare(block)
            return
        try:
            region = image if coords is None else region_crop(image, *coords)
            if mode == "diff":
                value = self._diff_value(block, region, previous, coords)
            elif mode == "shape":
                value = self._shape_value(block, region, previous, coords)
            elif mode == "template":
                value = self._template_value(block, region)
            else:
                logger.debug("compare %s: unknown MODE %r", block.id, mode)
                self._write_safe_compare(block)
                return
        except Exception as exc:  # noqa: BLE001 - one bad block must not abort a cycle
            logger.debug("compare %s: measurement failed: %s", block.id, exc)
            value = 0.0
        block.output("VALUE").set(float(value))
        block.output("Q").set(bool(value >= tolerance))

    @staticmethod
    def _crop_same(
        previous: np.ndarray,
        coords: tuple[int, int, int, int] | None,
    ) -> np.ndarray | None:
        """Crop the previous frame with the same coords; None when invalid."""
        if coords is None:
            return previous
        try:
            return region_crop(previous, *coords)
        except ValueError:
            return None

    def _diff_value(
        self,
        block: Block,
        region: np.ndarray,
        previous: np.ndarray | None,
        coords: tuple[int, int, int, int] | None,
    ) -> float:
        """Fraction of pixels that changed vs the previous frame's same region."""
        if previous is None:
            logger.debug("compare %s: diff mode with no previous frame yet", block.id)
            return 0.0
        prev_region = self._crop_same(previous, coords)
        if prev_region is None:
            return 0.0
        changed = (region != prev_region).any(axis=2)
        return float(changed.mean())

    def _shape_value(
        self,
        block: Block,
        region: np.ndarray,
        previous: np.ndarray | None,
        coords: tuple[int, int, int, int] | None,
    ) -> float:
        """Edge-map similarity of the region vs the previous frame (colors ignored)."""
        if previous is None:
            logger.debug("compare %s: shape mode with no previous frame yet", block.id)
            return 0.0
        prev_region = self._crop_same(previous, coords)
        if prev_region is None:
            return 0.0
        cur_edges = cv2.Canny(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY), 100, 200)
        prev_edges = cv2.Canny(cv2.cvtColor(prev_region, cv2.COLOR_BGR2GRAY), 100, 200)
        return float((cur_edges == prev_edges).mean())

    def _template_value(self, block: Block, region: np.ndarray) -> float:
        """Template-match score of the region vs the REFERENCE image file."""
        return _match_image(block, "REFERENCE", region)

    def _grab_frame(self) -> Frame | None:
        try:
            return self._backend.grab()
        except Exception as exc:  # noqa: BLE001 - a dead backend must not abort a cycle
            logger.debug("capture backend grab failed: %s", exc)
            return None

    @staticmethod
    def _write_safe(block: Block) -> None:
        block.output("VALUE").set(0.0)
        block.output("Q").set(False)

    def _measure_block(self, block: Block, image: np.ndarray) -> None:
        mode = str(block.input("MODE").value or "color")
        limit = _as_float(block.input("LIMIT").value, 0.5)
        try:
            region = self._region(image, block)
            if mode == "color":
                value = self._color_fraction(region, block)
            elif mode == "threshold":
                value = float(region.mean() / 255.0)
            elif mode == "template":
                value = _match_image(block, "TEMPLATE", region)
            elif mode == "bar":
                value = self._bar_fill_fraction(region, block)
            else:
                logger.debug("capture %s: unknown mode %r", block.id, mode)
                self._write_safe(block)
                return
        except Exception as exc:  # noqa: BLE001 - one bad block must not abort a cycle
            logger.debug("capture %s: measurement failed: %s", block.id, exc)
            value = 0.0
        block.output("VALUE").set(float(value))
        block.output("Q").set(bool(value >= limit))

    @staticmethod
    def _region(image: np.ndarray, block: Block) -> np.ndarray:
        spec = str(block.input("REGION").value or "")
        parsed = _parse_region(spec)
        if parsed is None:
            if spec == "":
                return image  # whole frame
            raise ValueError(f"malformed region spec {spec!r}")
        x, y, w, h = parsed
        unit = str(block.input("UNIT").value or "pixels")
        if unit == "percent":
            frame_h, frame_w = image.shape[0], image.shape[1]
            # Round the edges, not the size: x + w must not exceed the frame.
            right = round((x + w) / 100.0 * frame_w)
            bottom = round((y + h) / 100.0 * frame_h)
            x = round(x / 100.0 * frame_w)
            y = round(y / 100.0 * frame_h)
            w, h = max(1, right - x), max(1, bottom - y)
        elif unit != "pixels":
            logger.debug("capture %s: unknown unit %r; treating as pixels", block.id, unit)
        return region_crop(image, x, y, w, h)  # ValueError if out of bounds / degenerate

    @staticmethod
    def _bar_fill_fraction(region: np.ndarray, block: Block) -> float:
        bounds = _color_bounds(block)
        return 0.0 if bounds is None else float(bar_fill_fraction(region, *bounds))

    @staticmethod
    def _color_fraction(region: np.ndarray, block: Block) -> float:
        bounds = _color_bounds(block)
        return 0.0 if bounds is None else float(color_fraction(region, *bounds))
