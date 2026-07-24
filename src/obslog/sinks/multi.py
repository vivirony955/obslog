"""Fan-out sink (PRODUCT.md §7).

Dispatches each record to several sinks. The provider already fans out across its
configured sinks; ``Multi`` is for composing several sinks into one where a single
``Sink`` is expected.
"""

from __future__ import annotations

from obslog.api.protocols import Sink
from obslog.core.record import Record


class Multi:
    """A sink that forwards each record to every wrapped sink in order."""

    def __init__(self, *sinks: Sink) -> None:
        self._sinks = tuple(sinks)

    def emit(self, record: Record) -> None:
        for sink in self._sinks:
            sink.emit(record)
