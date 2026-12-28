"""Several IO providers behind the engine's two seams."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from input_automation.engine.wires import WireGraph

logger = logging.getLogger(__name__)

__all__ = ["IOBundle"]


class IOBundle:
    """Combines input and output providers for one run of a graph.

    Pass :meth:`read` and :meth:`write` to
    :class:`input_automation.engine.ScanExecutor`. Providers are callables
    ``provider(graph)``; ``open(graph)``, ``close()`` and ``problems`` are used
    where a provider has them.
    """

    def __init__(self, inputs: Sequence[Any] = (), outputs: Sequence[Any] = ()) -> None:
        self._inputs = tuple(inputs)
        self._outputs = tuple(outputs)

    @property
    def problems(self) -> list[str]:
        """What currently keeps the providers from doing their job."""
        return [
            problem
            for provider in (*self._inputs, *self._outputs)
            for problem in getattr(provider, "problems", ())
        ]

    def open(self, graph: WireGraph) -> None:
        """Prepare the devices ``graph`` needs before the first cycle."""
        for provider in (*self._inputs, *self._outputs):
            if hasattr(provider, "open"):
                provider.open(graph)

    def read(self, graph: WireGraph) -> None:
        for provider in self._inputs:
            provider(graph)

    def write(self, graph: WireGraph) -> None:
        for provider in self._outputs:
            provider(graph)

    def close(self) -> None:
        """Release all devices, outputs (held keys) first."""
        for provider in (*self._outputs, *self._inputs):
            try:
                provider.close()
            except Exception:  # the others still have to be released
                logger.exception("closing %s failed", type(provider).__name__)
