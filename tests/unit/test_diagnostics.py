"""M3 diagnostics tests (PRODUCT.md §13, DIAG-001..008)."""

from __future__ import annotations

import json

import pytest

import obslog
from obslog.diagnostics import (
    BundleSink,
    CheckCodes,
    CodeRegistry,
    UnknownErrorCode,
    build_bundle,
    bundle_to_json,
    hint,
)
from obslog.processors import Redact
from obslog.sinks import Pipeline
from obslog.testing import MemorySink


def _records(fn) -> list[object]:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    fn(provider.get_logger("app"))
    return sink.records


# -- error-code registry ---------------------------------------------------


def test_registry_register_get_and_contains() -> None:
    registry = CodeRegistry()
    entry = registry.register("DB_TIMEOUT", category="timeout", retryable=True, owner="data")
    assert registry.get("DB_TIMEOUT") is entry
    assert "DB_TIMEOUT" in registry
    assert "NOPE" not in registry
    assert entry.metadata == {"owner": "data"}


def test_check_codes_raises_on_unknown() -> None:
    records = _records(lambda log: log.error("x", error_code="MYSTERY"))
    processor = CheckCodes(CodeRegistry(), on_unknown="raise")
    with pytest.raises(UnknownErrorCode):
        processor.process(records[0])


def test_check_codes_warns_on_unknown() -> None:
    records = _records(lambda log: log.error("x", error_code="MYSTERY"))
    processor = CheckCodes(CodeRegistry(), on_unknown="warn")
    with pytest.warns(UserWarning, match="unregistered error_code"):
        processor.process(records[0])


def test_check_codes_ignores_records_without_a_code() -> None:
    records = _records(lambda log: log.info("plain"))
    processor = CheckCodes(CodeRegistry(), on_unknown="raise")
    assert processor.process(records[0]) is records[0]


def test_check_codes_annotates_hint_from_registry() -> None:
    registry = CodeRegistry()
    registry.register("DB_TIMEOUT", category="timeout", retryable=True)
    records = _records(lambda log: log.error("x", error_code="DB_TIMEOUT"))
    out = CheckCodes(registry, annotate=True).process(records[0])
    assert out.hint == {"category": "timeout", "retryable": True}


def test_check_codes_rejects_bad_on_unknown() -> None:
    with pytest.raises(ValueError, match="on_unknown"):
        CheckCodes(CodeRegistry(), on_unknown="explode")


# -- hints -----------------------------------------------------------------


def test_hint_helper_builds_plain_dict() -> None:
    assert hint(category="timeout", retryable=False, attempts=3) == {
        "category": "timeout",
        "retryable": False,
        "attempts": 3,
    }


def test_hint_is_carried_verbatim_on_record() -> None:
    records = _records(lambda log: log.error("x", hint=hint(category="timeout")))
    assert records[0].hint == {"category": "timeout"}


# -- diagnostic bundle -----------------------------------------------------


def _build_tree(log: object) -> None:
    with obslog.context(execution_id="root"):
        log.info("start")
        with log.operation("charge"):
            log.info("inner")


def test_bundle_builds_causal_tree_and_flat_records() -> None:
    records = _records(_build_tree)
    bundle = build_bundle(records)
    assert bundle["bundle_version"] == "1.0"
    assert bundle["record_count"] == len(records)
    assert isinstance(bundle["records"], list)

    executions = bundle["executions"]
    assert isinstance(executions, list)
    root = executions[0]
    assert root["execution_id"] == "root"
    # the operation created a child execution linked to root
    children = root["children"]
    assert isinstance(children, list)
    assert len(children) == 1
    assert children[0]["operation"] == "charge"
    assert children[0]["parent_execution"] == "root"


def test_bundle_is_deterministic() -> None:
    records = _records(_build_tree)
    assert bundle_to_json(build_bundle(records)) == bundle_to_json(build_bundle(records))


def test_bundle_sink_collects_and_serializes() -> None:
    sink = BundleSink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    provider.get_logger("app").info("e", a=1)
    parsed = json.loads(sink.to_json())
    assert parsed["record_count"] == 1
    sink.clear()
    assert sink.records == []


def test_bundle_redaction_via_pipeline() -> None:
    sink = BundleSink()
    provider = obslog.Telemetry(level="TRACE", sinks=[Pipeline([Redact(["password"])], sink)])
    provider.get_logger("app").info("login", password="hunter2", user="alice")
    bundle = sink.bundle()
    records = bundle["records"]
    assert isinstance(records, list)
    assert records[0]["metadata"] == {"password": "***", "user": "alice"}
