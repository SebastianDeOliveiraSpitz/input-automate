"""Undo and redo: a list of what the diagram looked like after each change."""

from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer, Signal

from input_automation.gui.canvas import BlockCanvas, DiagramState

MERGE_WITHIN_S = 1.5  # edits of the same setting in quick succession are one step
MAX_STEPS = 200


class History(QObject):
    """Records the states of a canvas and goes back and forth between them.

    One user action often emits several change signals, for example deleting a
    block with its wires. The state is therefore recorded once control returns
    to the event loop.
    """

    changed = Signal()  # what can be undone or redone

    def __init__(
        self, canvas: BlockCanvas, clock: Callable[[], float] = time.monotonic
    ) -> None:
        super().__init__(canvas)
        self._canvas = canvas
        self._clock = clock
        self._pending = QTimer(self)
        self._pending.setSingleShot(True)
        self._pending.setInterval(0)
        self._pending.timeout.connect(self.commit)
        canvas.graphChanged.connect(self._pending.start)
        canvas.layoutChanged.connect(self._pending.start)
        self.reset()

    def reset(self) -> None:
        """Forget everything; the current diagram is the start."""
        self._pending.stop()
        self._states = [self._canvas.state()]
        self._index = 0
        self._last_setting: tuple[str, str] | None = None
        self._last_time = 0.0
        self.changed.emit()

    def commit(self) -> None:
        """Record the current diagram if it differs from the last state."""
        self._pending.stop()
        state = self._canvas.state()
        current = self._states[self._index]
        if state == current:
            return
        now = self._clock()
        setting = _changed_setting(current, state)
        del self._states[self._index + 1 :]
        if (
            setting is not None
            and setting == self._last_setting
            and now - self._last_time < MERGE_WITHIN_S
        ):
            self._states[self._index] = state
        else:
            self._states.append(state)
            del self._states[:-MAX_STEPS]
            self._index = len(self._states) - 1
        self._last_setting, self._last_time = setting, now
        self.changed.emit()

    def can_undo(self) -> bool:
        return self._index > 0

    def can_redo(self) -> bool:
        return self._index < len(self._states) - 1

    def undo(self) -> None:
        self.commit()
        if self.can_undo():
            self._go_to(self._index - 1)

    def redo(self) -> None:
        self.commit()
        if self.can_redo():
            self._go_to(self._index + 1)

    def _go_to(self, index: int) -> None:
        self._index = index
        self._last_setting = None
        self._canvas.restore(self._states[index])
        self._pending.stop()  # going back is not a new change
        self.changed.emit()


def _changed_setting(before: DiagramState, after: DiagramState) -> tuple[str, str] | None:
    """Block and pin if a single setting is the only difference."""
    if before.wires != after.wires or len(before.blocks) != len(after.blocks):
        return None
    changed = [(a, b) for a, b in zip(before.blocks, after.blocks, strict=True) if a != b]
    if len(changed) != 1:
        return None
    old, new = changed[0]
    if old._replace(parameters=()) != new._replace(parameters=()):
        return None
    names = {name for name, _value in set(old.parameters) ^ set(new.parameters)}
    return (new.block_id, names.pop()) if len(names) == 1 else None
