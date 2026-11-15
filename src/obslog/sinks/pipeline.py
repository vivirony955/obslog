"""Processor pipeline sink (PRODUCT.md §7, FR-004, NFR-SEC-002).

``Pipeline`` is the sink that hosts the ordered, typed processor stage. It applies
each processor to the record in order and forwards the result to a downstream sink;
if any processor returns ``None`` the record is dropped (sampling). Because the
pipeline runs *before* the downstream sink formats/exports, redaction placed here runs
before any exporter (NFR-SEC-002). The provider composes this automatically when
processors are configured; it can also be used directly.
"""

from __future__ import annotations

from collections.abc import Iterable

from obslog.api.protocols import Processor, Sink
from obslog.core.record import Record


class Pipeline:
    """A sink that runs processors in order, then forwards to a downstream sink."""

    def __init__(self, processors: Iterable[Processor], sink: Sink) -> None:
        self._processors = tuple(processors)
        self._sink = sink

    def emit(self, record: Record) -> None:
        current: Record = record
        for processor in self._processors:
            result = processor.process(current)
            if result is None:
                return  # dropped by a processor (e.g. sampling)
            current = result
        self._sink.emit(current)

    def flush(self) -> None:
        flush = getattr(self._sink, "flush", None)
        if callable(flush):
            flush()

    def close(self) -> None:
        """Close the downstream sink through whichever of ``close``/``shutdown`` it offers."""
        for name in ("close", "shutdown"):
            method = getattr(self._sink, name, None)
            if callable(method):
                method()
                break
