"""Batching sink (PRODUCT.md FR-005, NFR-PERF-006, NFR-MAINT-007).

Buffers records and flushes them to a downstream sink in batches, by size and/or on a
background time interval. This is an *optional* sink concern — it does not change the
core ``Sink`` contract. If the downstream sink exposes ``emit_batch(records)`` it is
used; otherwise records are replayed one at a time.

Buffered records are flushed on ``flush()``, ``close()``, context-manager exit, and via
an ``atexit`` safety net so a clean process exit does not lose them. A downstream
failure is reported and isolated, the records it cost are counted (``stats()``), and
the background flusher keeps running. Neither the safety net nor the flusher keeps the
sink alive: an abandoned ``Batching`` is collected, and its thread stops.

After ``os.fork()`` the child starts with an empty buffer — the parent still holds those
records and delivers them — and with its own flusher.
"""

from __future__ import annotations

import atexit
import contextlib
import threading
import weakref
from types import TracebackType

from obslog.api.protocols import Sink
from obslog.core import forksafe
from obslog.core.notices import Notices
from obslog.core.record import Record


def _flush_at_exit(reference: weakref.ReferenceType[Batching]) -> None:
    batching = reference()
    if batching is not None:
        with contextlib.suppress(Exception):
            batching.flush()


def _flusher(
    reference: weakref.ReferenceType[Batching], stop: threading.Event, interval: float
) -> None:
    """Flush every ``interval`` seconds; holds the sink only while it flushes."""
    while not stop.wait(interval):
        batching = reference()
        if batching is None:
            return
        try:
            batching.flush()
        except Exception as exc:
            # A downstream failure must not kill the flusher (NFR-MAINT-004): the batch
            # that failed is counted as dropped, later batches are still delivered.
            batching._notices(
                "flush", f"sink Batching failed to flush: {type(exc).__name__}: {exc}"
            )
        finally:
            del batching


class Batching:
    """A sink that buffers records and flushes them downstream in batches.

    Args:
        sink: Where batches go; its ``emit_batch`` is used when it has one.
        max_batch: Flush as soon as this many records are buffered.
        flush_interval: Also flush every this many seconds, from a background thread;
            ``None`` flushes only by size and on ``flush()``/``close()``.
    """

    def __init__(
        self, sink: Sink, *, max_batch: int = 100, flush_interval: float | None = None
    ) -> None:
        if max_batch < 1:
            raise ValueError(f"max_batch must be >= 1, got {max_batch}")
        if flush_interval is not None and flush_interval <= 0:
            raise ValueError(f"flush_interval must be > 0, got {flush_interval}")
        self._sink = sink
        self._max_batch = max_batch
        self._interval = flush_interval
        self._notices = Notices()
        self._counters = {"batches": 0, "delivered": 0, "dropped": 0}
        self._closed = False
        self._start_over()
        forksafe.track(self)
        atexit.register(_flush_at_exit, weakref.ref(self))

    def _start_over(self) -> None:
        self._buffer: list[Record] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._timer: threading.Thread | None = None
        if self._interval is not None and not self._closed:
            self._timer = threading.Thread(
                target=_flusher,
                args=(weakref.ref(self), self._stop, self._interval),
                name="obslog-batching",
                daemon=True,
            )
            self._timer.start()
            # Stop the thread once nothing else refers to this sink.
            weakref.finalize(self, self._stop.set)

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
        flush = getattr(self._sink, "flush", None)
        if callable(flush):
            flush()

    def close(self) -> None:
        """Stop the background flusher (if any), flush what remains, close the sink.

        The sink is closed through whichever of ``close``/``shutdown`` it offers. A
        record emitted afterwards is still buffered and delivered by ``flush()``.
        """
        self._closed = True
        self._stop.set()
        timer = self._timer
        if timer is not None and timer is not threading.current_thread():
            timer.join(timeout=5.0)
        self._timer = None
        self.flush()
        for name in ("close", "shutdown"):
            method = getattr(self._sink, name, None)
            if callable(method):
                method()
                break

    def stats(self) -> dict[str, int]:
        """Return ``buffered`` (now), and totals: ``batches`` and ``delivered``
        (records) that reached the downstream sink, and ``dropped`` (records in batches
        it refused)."""
        with self._lock:
            return {"buffered": len(self._buffer), **self._counters}

    def _drain(self, batch: list[Record]) -> None:
        emit_batch = getattr(self._sink, "emit_batch", None)
        try:
            if callable(emit_batch):
                emit_batch(batch)
            else:
                for record in batch:
                    self._sink.emit(record)
        except Exception:
            with self._lock:
                self._counters["dropped"] += len(batch)
            raise
        with self._lock:
            self._counters["batches"] += 1
            self._counters["delivered"] += len(batch)

    def _after_fork(self) -> None:
        self._start_over()

    def __enter__(self) -> Batching:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
