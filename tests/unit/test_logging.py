"""M1 logging MVP tests (PRODUCT.md FR-023).

Covers emission + schema, bound/ambient context, level gating, structured errors,
operations (success + failure), lazy fields, deterministic JSON, and isolated
providers.
"""

from __future__ import annotations

import json

import pytest

import obslog
from obslog.testing import FrozenClock, MemorySink, SequentialIds, capture


def test_basic_emission_and_schema() -> None:
    with capture() as records:
        log = obslog.get_logger("test.mod")
        log.info("order.completed", order_id=7, duration_ms=12)

    assert len(records) == 1
    r = records[0]
    assert r.schema_version == "1.1"
    assert r.event == "order.completed"
    assert r.level == "INFO"
    assert r.severity_number == 9
    assert r.severity_text == "INFO"
    assert r.module == "test.mod"
    # Application data lands under metadata, never the reserved schema (SCHEMA-002).
    assert r.metadata == {"order_id": 7, "duration_ms": 12}


def test_bound_and_ambient_context_promote_to_reserved_fields() -> None:
    with capture() as records:
        log = obslog.get_logger("t").bind(component="checkout")
        with obslog.context(execution_id="exec-1", trace_id="tr-1", tenant="acme"):
            log.info("step.done")

    r = records[0]
    assert r.component == "checkout"  # bound, promoted
    assert r.execution_id == "exec-1"  # ambient, promoted (reserved)
    assert r.trace_id == "tr-1"
    assert r.metadata == {"tenant": "acme"}  # ambient, non-reserved -> metadata


def test_bind_is_immutable() -> None:
    base = obslog.get_logger("t")
    bound = base.bind(component="x")
    assert base is not bound
    with capture() as records:
        base.info("e")
    assert records[0].component is None


def test_call_fields_override_bound_and_ambient() -> None:
    with capture() as records:
        log = obslog.get_logger("t").bind(component="bound")
        with obslog.context(component="ambient"):
            log.info("e", component="call")
    assert records[0].component == "call"


def test_level_gating() -> None:
    with capture(level="WARNING") as records:
        log = obslog.get_logger("t")
        log.info("ignored")
        log.warning("kept")
        log.error("kept2")
    assert [r.event for r in records] == ["kept", "kept2"]


def test_structured_error_and_code() -> None:
    with capture() as records:
        log = obslog.get_logger("t")
        try:
            raise ValueError("boom")
        except ValueError as exc:
            log.error("op.failed", error=exc, error_code="DB_TIMEOUT")

    r = records[0]
    assert r.level == "ERROR"
    assert r.error_code == "DB_TIMEOUT"
    assert r.error is not None
    assert r.error["type"] == "ValueError"
    assert r.error["message"] == "boom"
    assert r.error["code"] == "DB_TIMEOUT"
    assert "ValueError: boom" in str(r.error["stack"])


def test_operation_success_records_duration_and_linkage() -> None:
    with capture() as records:
        log = obslog.get_logger("t")
        with obslog.context(execution_id="root"), log.operation("charge", phase="pay") as op:
            op.set(amount=100)

    r = records[0]
    assert r.event == "charge"
    assert r.operation == "charge"
    assert r.phase == "pay"
    assert r.level == "INFO"
    assert r.duration_ns is not None and r.duration_ns >= 0
    assert r.parent_execution == "root"  # causal linkage (CTX-004)
    assert r.execution_id is not None and r.execution_id != "root"
    assert r.metadata == {"amount": 100}


def test_operation_failure_emits_error_and_reraises() -> None:
    with capture() as records:
        log = obslog.get_logger("t")
        with pytest.raises(ValueError), log.operation("charge"):
            raise ValueError("nope")

    r = records[0]
    assert r.level == "ERROR"
    assert r.operation == "charge"
    assert r.error is not None and r.error["type"] == "ValueError"
    assert r.duration_ns is not None


def _deterministic() -> tuple[obslog.Logger, MemorySink]:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], id_generator=SequentialIds())
    return provider.get_logger("t"), sink


def test_nested_operations_carry_the_root_execution() -> None:
    log, sink = _deterministic()
    with obslog.context(execution_id="root"):
        log.info("in.root")
        with log.operation("outer"):
            log.info("in.outer")
            with log.operation("inner"):
                log.info("in.inner")
        log.info("back.in.root")

    by_event = {record.event: record for record in sink.records}
    # The root's own records omit it: there the group key is execution_id (CTX-006).
    assert by_event["in.root"].root_execution is None
    assert by_event["back.in.root"].root_execution is None
    assert by_event["in.outer"].root_execution == "root"
    # Inherited through every level: it names the root, not the parent.
    assert by_event["in.inner"].root_execution == "root"
    assert by_event["in.inner"].parent_execution == by_event["in.outer"].execution_id
    assert by_event["inner"].root_execution == "root"  # completion records too
    assert by_event["outer"].root_execution == "root"


def test_outermost_operation_is_its_own_root() -> None:
    log, sink = _deterministic()
    with log.operation("job"):
        log.info("in.job")
        with log.operation("step"):
            log.info("in.step")

    by_event = {record.event: record for record in sink.records}
    assert by_event["in.job"].execution_id == "id-1"
    assert by_event["in.job"].root_execution is None
    assert by_event["job"].root_execution is None
    assert by_event["in.step"].root_execution == "id-1"
    # Every record of the unit of work shares one key, whatever its depth.
    keys = {record.root_execution or record.execution_id for record in sink.records}
    assert keys == {"id-1"}


def test_root_execution_is_a_reserved_field_and_serializes_in_canonical_order() -> None:
    log, sink = _deterministic()
    with obslog.context(execution_id="child", parent_execution="parent", root_execution="r"):
        log.info("linked.by.hand", other=1)

    [record] = sink.records
    assert record.root_execution == "r"  # promoted, like the other correlation fields
    assert record.metadata == {"other": 1}
    keys = list(record.to_dict())
    assert keys.index("root_execution") == keys.index("parent_execution") + 1


def test_lazy_not_evaluated_when_disabled() -> None:
    calls: list[int] = []

    def expensive() -> str:
        calls.append(1)
        return "value"

    with capture(level="ERROR") as records:
        obslog.get_logger("t").debug("e", data=obslog.lazy(expensive))

    assert calls == []
    assert records == []


def test_lazy_evaluated_when_enabled() -> None:
    with capture() as records:
        obslog.get_logger("t").info("e", data=obslog.lazy(lambda: "value"))
    assert records[0].metadata == {"data": "value"}


def test_json_formatter_is_deterministic_and_sorted() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    provider.get_logger("t").info("e", b=2, a=1)

    out1 = obslog.formats.json().format(sink.records[0])
    out2 = obslog.formats.json().format(sink.records[0])
    assert out1 == out2  # deterministic (DIAG-004)

    parsed = json.loads(out1)
    assert parsed["event"] == "e"
    assert parsed["metadata"] == {"a": 1, "b": 2}
    # sort_keys means metadata keys are alphabetically ordered in the raw string.
    assert out1.index('"a":1') < out1.index('"b":2')


def test_isolated_provider_does_not_touch_global_state() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    provider.get_logger("lib").info("x")
    assert len(sink.records) == 1


def test_deterministic_clock_and_ids() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[sink], clock=FrozenClock(), id_generator=SequentialIds()
    )
    log = provider.get_logger("t")
    with log.operation("op"):
        pass

    r = sink.records[0]
    assert r.timestamp == "2026-01-01T00:00:00+00:00"
    assert r.execution_id == "id-1"
    assert r.duration_ns == 0


def test_null_logger_emits_nothing() -> None:
    log = obslog.testing.null_logger()
    # Should not raise and should produce no output.
    log.info("ignored", a=1)
    log.error("ignored2")
