"""Hot-path benchmarks (PRODUCT.md NFR-PERF-005).

Deselected by default (marked ``benchmark``); run with::

    pytest tests/benchmarks -m benchmark

Requires the ``pytest-benchmark`` plugin (in the ``dev`` extra).
"""

from __future__ import annotations

import pytest

import obslog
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
