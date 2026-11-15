"""Batching sink (PRODUCT.md FR-005, NFR-PERF-006).

Buffers records and flushes them to a downstream sink in batches, by size and/or on a
background time interval. This is an *optional* sink concern — it does not change the
core ``Sink`` contract. If the downstream sink exposes ``emit_batch(records)`` it is
used; otherwise records are replayed one at a time.

Buffered records are flushed on ``flush()``, ``close()``, context-manager exit, and via
an ``atexit`` safety net so a clean process exit does not lose them. A downstream
failure during a background flush is reported and isolated; the flusher keeps running.
"""

from __future__ import annotations

import atexit
import contextlib
import sys
import threading
from types import TracebackType

from obslog.api.protocols import Sink
from obslog.core.record import Record


class Batching:
    """A sink that buffers records and flushes them downstream in batches."""

    def __init__(
        self, sink: Sink, *, max_batch: int = 100, flush_interval: float | None = None
    ) -> None:
        if max_batch < 1:
            raise ValueError(f"max_batch must be >= 1, got {max_batch}")
        if flush_interval is not None and flush_interval <= 0:
            raise ValueError(f"flush_interval must be > 0, got {flush_interval}")
        self._sink = sink
        self._max_batch = max_batch
        self._buffer: list[Record] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._timer: threading.Thread | None = None
        if flush_interval is not None:
            self._timer = threading.Thread(
                target=self._run, args=(flush_interval,), name="obslog-batching", daemon=True
            )
            self._timer.start()
        atexit.register(self.flush)

    def emit(self, record: Record) -> None:
        batch: list[Record] | None = None
        with self._lock:
            self._buffer.append(record)
            if len(self._buffer) >= self._max_batch:
                batch = self._buffer
                self._buffer = []
        if batch is not None:
            self._drain(batch)

    def flush(self) -> None:
        """Flush any buffered records to the downstream sink."""
        with self._lock:
            batch = self._buffer
            self._buffer = []
        if batch:
            self._drain(batch)

    def close(self) -> None:
        """Stop the background flusher (if any) and flush remaining records."""
        self._stop.set()
        if self._timer is not None:
            self._timer.join(timeout=5.0)
            self._timer = None
        self.flush()

    def _drain(self, batch: list[Record]) -> None:
        emit_batch = getattr(self._sink, "emit_batch", None)
        if callable(emit_batch):
            emit_batch(batch)
        else:
            for record in batch:
                self._sink.emit(record)

    def _run(self, interval: float) -> None:
        while not self._stop.wait(interval):
            try:
                self.flush()
            except Exception as exc:
                # A downstream failure must not kill the flusher (NFR-MAINT-004): the
                # batch that failed is lost, but later batches are still delivered.
                with contextlib.suppress(Exception):
                    print(
                        f"[obslog] sink Batching failed to flush: {type(exc).__name__}: {exc}",
                        file=sys.stderr,
                    )

    def __enter__(self) -> Batching:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
