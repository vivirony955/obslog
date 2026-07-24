"""M2 processor tests (PRODUCT.md FR-004, NFR-SEC-001..002)."""

from __future__ import annotations

import random

import obslog
from obslog.processors import Enrich, Redact, Sample
from obslog.sinks import Pipeline
from obslog.testing import MemorySink


def _record(**call: object) -> object:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m").info("evt", **call)
    return sink.records[0]


# -- redaction -------------------------------------------------------------


def test_redact_masks_matching_keys_case_insensitive() -> None:
    record = _record(password="hunter2", Token="abc", user="alice")
    out = Redact(["password", "token"]).process(record)
    assert out.metadata == {"password": "***", "Token": "***", "user": "alice"}


def test_redact_recurses_into_nested_structures() -> None:
    record = _record(auth={"secret": "s", "keep": 1}, items=[{"secret": "s2"}])
    out = Redact(["secret"]).process(record)
    assert out.metadata == {"auth": {"secret": "***", "keep": 1}, "items": [{"secret": "***"}]}


def test_redact_is_immutable_and_scrubs_hint() -> None:
    record = _record(password="p", hint={"password": "p2"})
    out = Redact(["password"]).process(record)
    assert out is not record
    assert record.metadata == {"password": "p"}  # original untouched
    assert out.metadata == {"password": "***"}
    assert out.hint == {"password": "***"}


def test_redact_noop_when_no_metadata_or_hint() -> None:
    record = _record()  # no metadata, no hint
    assert Redact(["anything"]).process(record) is record


def test_redact_runs_before_exporter_via_provider() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], processors=[Redact(["password"])])
    provider.get_logger("t").info("login", password="hunter2", user="alice")
    assert sink.records[0].metadata == {"password": "***", "user": "alice"}


# -- sampling --------------------------------------------------------------


def test_sample_rate_zero_drops_non_errors_but_keeps_errors() -> None:
    sampler = Sample(0.0, rng=random.Random(0))
    assert sampler.process(_record()) is None  # INFO dropped
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("t").error("boom")
    assert sampler.process(sink.records[0]) is not None  # ERROR always kept


def test_sample_rate_one_keeps_everything() -> None:
    sampler = Sample(1.0, rng=random.Random(0))
    assert sampler.process(_record()) is not None


def test_sample_rejects_out_of_range_rate() -> None:
    import pytest

    with pytest.raises(ValueError, match="must be between"):
        Sample(2.0)


def test_sample_in_pipeline_drops_records() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[sink], processors=[Sample(0.0, always=None, rng=random.Random(0))]
    )
    provider.get_logger("t").info("dropped")
    assert sink.records == []


# -- enrichment ------------------------------------------------------------


def test_enrich_adds_fields_without_overwriting() -> None:
    record = _record(user="alice")
    out = Enrich(region="eu", user="bob").process(record)
    assert out.metadata == {"user": "alice", "region": "eu"}  # existing 'user' preserved


def test_enrich_noop_returns_same_record() -> None:
    record = _record(a=1)
    assert Enrich().process(record) is record  # no fields to add -> unchanged


# -- pipeline --------------------------------------------------------------


def test_pipeline_short_circuits_on_drop() -> None:
    class DropAll:
        def process(self, record: object) -> object | None:
            return None

    inner = MemorySink()
    Pipeline([DropAll()], inner).emit(_record())  # type: ignore[arg-type]
    assert inner.records == []


def test_pipeline_fans_out_across_multiple_sinks() -> None:
    a, b = MemorySink(), MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[a, b], processors=[Enrich(env="test")])
    provider.get_logger("t").info("e")
    assert a.records[0].metadata == {"env": "test"}
    assert b.records[0].metadata == {"env": "test"}


def test_pipeline_flush_delegates() -> None:
    flushed = []

    class FlushSink:
        def emit(self, record: object) -> None: ...

        def flush(self) -> None:
            flushed.append(True)

    Pipeline([], FlushSink()).flush()
    assert flushed == [True]
