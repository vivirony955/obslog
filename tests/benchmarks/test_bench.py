"""Hot-path benchmarks (PRODUCT.md NFR-PERF-005).

Deselected by default (marked ``benchmark``); run with::

    pytest tests/benchmarks -m benchmark

Requires the ``pytest-benchmark`` plugin (in the ``dev`` extra).
"""

from __future__ import annotations

import pytest

import obslog
from obslog.diagnostics import FlightRecorder
from obslog.sinks import Null

pytestmark = pytest.mark.benchmark


def _logger(level: str = "INFO") -> object:
    return obslog.Telemetry(level=level, sinks=[Null()]).get_logger("bench")


def test_bench_enabled_emit(benchmark: object) -> None:
    log = _logger("TRACE")
    benchmark(lambda: log.info("order.completed", order_id=7, duration_ms=12))


def test_bench_disabled_emit(benchmark: object) -> None:
    # Level above the call: must short-circuit before building a record (NFR-PERF-001).
    log = _logger("ERROR")
    benchmark(lambda: log.debug("order.completed", order_id=7, duration_ms=12))


def test_bench_bind(benchmark: object) -> None:
    log = _logger("TRACE")
    benchmark(lambda: log.bind(request_id="r-1", component="checkout"))


def test_bench_emit_with_context(benchmark: object) -> None:
    log = _logger("TRACE")

    def run() -> None:
        with obslog.context(execution_id="x", trace_id="t"):
            log.info("e", a=1)

    benchmark(run)


# -- flight recorder (NFR-PERF-007) ----------------------------------------
#
# Compare with ``test_bench_enabled_emit``: the difference is what the recorder adds to
# an emit. A retained record is built but never serialized or written.


def _recorder_logger() -> object:
    recorder = FlightRecorder(Null(), live_level="INFO")
    return obslog.Telemetry(level="DEBUG", sinks=[recorder]).get_logger("bench")


def test_bench_recorder_retained_emit(benchmark: object) -> None:
    # Below the live level: retained in the ring, not forwarded.
    log = _recorder_logger()
    with obslog.context(execution_id="x"):
        benchmark(lambda: log.debug("order.completed", order_id=7, duration_ms=12))


def test_bench_recorder_live_emit(benchmark: object) -> None:
    # At the live level: retained and forwarded as it happens.
    log = _recorder_logger()
    with obslog.context(execution_id="x"):
        benchmark(lambda: log.info("order.completed", order_id=7, duration_ms=12))


def test_bench_recorder_many_trees(benchmark: object) -> None:
    # Steady state under load: the ring is full, so every emit also evicts.
    recorder = FlightRecorder(Null(), live_level="INFO", max_records=2_000)
    log = obslog.Telemetry(level="DEBUG", sinks=[recorder]).get_logger("bench")
    counter = iter(range(10**9))

    def run() -> None:
        with obslog.context(execution_id=f"req-{next(counter) % 5_000}"):
            log.debug("order.completed", order_id=7, duration_ms=12)

    benchmark(run)
