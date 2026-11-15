"""M3 snapshot-testing tests (PRODUCT.md FR-021, FR-022)."""

from __future__ import annotations

import obslog
from obslog.testing import MemorySink, normalize_record, snapshot, snapshot_json


def _records(fn) -> list[object]:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    fn(provider.get_logger("app"))
    return sink.records


def test_snapshot_normalizes_volatile_fields() -> None:
    records = _records(lambda log: log.info("e", value=1))
    [snap] = snapshot(records)
    assert snap["timestamp"] == "<timestamp>"
    assert snap["timestamp_monotonic_ns"] == "<monotonic>"
    assert snap["event"] == "e"
    assert snap["metadata"] == {"value": 1}
    assert snap["resource"]["host.name"] == "<host>"
    assert snap["resource"]["process.pid"] == "<pid>"


def test_snapshot_preserves_correlation_structure() -> None:
    def emit(log: object) -> None:
        with obslog.context(execution_id="abc123", trace_id="abc123"):
            log.info("a")
            log.info("b")

    snaps = snapshot(_records(emit))
    # Same id -> same token across records and fields.
    assert snaps[0]["execution_id"] == "<id:1>"
    assert snaps[0]["trace_id"] == "<id:1>"
    assert snaps[1]["execution_id"] == "<id:1>"


def test_snapshot_normalizes_root_execution_like_the_other_ids() -> None:
    def emit(log: object) -> None:
        with obslog.context(execution_id="abc123"), log.operation("op"):
            log.info("inner")

    inner, _completion = snapshot(_records(emit))
    assert inner["execution_id"] == "<id:1>"  # the generated operation id
    assert inner["parent_execution"] == "<id:2>"
    assert inner["root_execution"] == "<id:2>"  # the same execution: the same token


def test_snapshot_normalizes_error_stack_and_duration() -> None:
    def emit(log: object) -> None:
        with log.operation("op"):
            pass

    [snap] = snapshot(_records(emit))
    assert snap["duration_ns"] == "<duration>"


def test_snapshot_normalizes_error_stack() -> None:
    def emit(log: object) -> None:
        try:
            raise ValueError("boom")
        except ValueError as exc:
            log.error("failed", error=exc, error_code="X1")

    [snap] = snapshot(_records(emit))
    assert snap["error"]["stack"] == "<stack>"
    assert snap["error"]["type"] == "ValueError"
    assert snap["error_code"] == "X1"


def test_snapshot_is_stable_across_runs() -> None:
    make = lambda log: log.info("e", a=1)  # noqa: E731
    assert snapshot_json(_records(make)) == snapshot_json(_records(make))


def test_normalize_record_directly() -> None:
    data = {"event": "e", "timestamp": "2026-01-01T00:00:00+00:00", "execution_id": "x"}
    out = normalize_record(data, {})
    assert out == {"event": "e", "timestamp": "<timestamp>", "execution_id": "<id:1>"}
