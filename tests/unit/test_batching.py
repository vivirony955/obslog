"""M4 batching-sink tests (PRODUCT.md FR-005, NFR-PERF-006)."""

from __future__ import annotations

import time

import pytest

import obslog
from obslog.sinks import Batching
from obslog.testing import MemorySink


def _emit(sink: object, n: int) -> None:
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    log = provider.get_logger("b")
    for i in range(n):
        log.info("e", i=i)


def test_batches_flush_at_max_size() -> None:
    downstream = MemorySink()
    batching = Batching(downstream, max_batch=3)
    _emit(batching, 7)
    # Two full batches of 3 have flushed; one record remains buffered.
    assert len(downstream.records) == 6
    batching.flush()
    assert len(downstream.records) == 7


def test_flush_drains_partial_buffer() -> None:
    downstream = MemorySink()
    batching = Batching(downstream, max_batch=100)
    _emit(batching, 5)
    assert downstream.records == []  # nothing reached max
    batching.flush()
    assert len(downstream.records) == 5


def test_context_manager_flushes_on_exit() -> None:
    downstream = MemorySink()
    with Batching(downstream, max_batch=100) as batching:
        _emit(batching, 4)
        assert downstream.records == []
    assert len(downstream.records) == 4


def test_uses_emit_batch_when_available() -> None:
    class BatchAware:
        def __init__(self) -> None:
            self.batches: list[int] = []

        def emit(self, record: object) -> None:  # pragma: no cover - not expected
            raise AssertionError("emit_batch should be preferred")

        def emit_batch(self, records: list[object]) -> None:
            self.batches.append(len(records))

    downstream = BatchAware()
    batching = Batching(downstream, max_batch=2)
    _emit(batching, 4)
    assert downstream.batches == [2, 2]


def test_background_interval_flush() -> None:
    downstream = MemorySink()
    batching = Batching(downstream, max_batch=1000, flush_interval=0.02)
    try:
        _emit(batching, 3)
        deadline = time.monotonic() + 2.0
        while not downstream.records and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(downstream.records) == 3
    finally:
        batching.close()


def test_background_flusher_survives_a_downstream_failure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Flaky:
        def __init__(self) -> None:
            self.calls = 0
            self.delivered = 0

        def emit(self, record: object) -> None:
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError("downstream hiccup")
            self.delivered += 1

    def wait_for(condition: object) -> None:
        deadline = time.monotonic() + 5.0
        while not condition() and time.monotonic() < deadline:  # type: ignore[operator]
            time.sleep(0.01)

    downstream = Flaky()
    batching = Batching(downstream, max_batch=1000, flush_interval=0.02)
    try:
        _emit(batching, 1)
        wait_for(lambda: downstream.calls >= 1)  # the background flush hits the failure
        _emit(batching, 1)
        wait_for(lambda: downstream.delivered >= 1)
        # The flusher is still running, so the later record is delivered (NFR-MAINT-004).
        assert downstream.delivered == 1
    finally:
        batching.close()
    assert "Batching failed to flush: ConnectionError" in capsys.readouterr().err


def test_invalid_arguments() -> None:
    with pytest.raises(ValueError, match="max_batch"):
        Batching(MemorySink(), max_batch=0)
    with pytest.raises(ValueError, match="flush_interval"):
        Batching(MemorySink(), flush_interval=0)
