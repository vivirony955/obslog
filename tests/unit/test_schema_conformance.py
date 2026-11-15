"""Published-schema conformance (PRODUCT.md DIAG-007, DIAG-011, SCHEMA-001, SCHEMA-009).

The JSON Schemas in ``schemas/`` are the machine contract for consumers. These tests
validate what the SDK actually emits against them, and keep the Record dataclass and its
schema from drifting apart.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

import obslog
from obslog.core.record import SCHEMA_VERSION, Record
from obslog.diagnostics import (
    BUNDLE_SCHEMA_VERSION,
    INCIDENT_SCHEMA_VERSION,
    BundleSink,
    FlightRecorder,
    Incident,
    hint,
)
from obslog.testing import MemorySink

jsonschema = pytest.importorskip("jsonschema")
referencing = pytest.importorskip("referencing")

SCHEMAS = Path(__file__).resolve().parents[2] / "schemas"
NAMES = ("record", "bundle", "incident")


def _load(name: str) -> dict[str, object]:
    return json.loads((SCHEMAS / f"obslog.{name}.schema.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def validators() -> dict[str, object]:
    schemas = {name: _load(name) for name in NAMES}
    registry = referencing.Registry().with_resources(
        [(schema["$id"], referencing.Resource.from_contents(schema)) for schema in schemas.values()]
    )
    return {
        name: jsonschema.Draft202012Validator(schema, registry=registry)
        for name, schema in schemas.items()
    }


def _violations(validator: object, document: object) -> list[str]:
    return [error.message for error in validator.iter_errors(document)]  # type: ignore[attr-defined]


def _scenario(log: obslog.Logger) -> None:
    """Exercise every reserved field the Logger populates."""
    log = log.bind(component="checkout")
    with obslog.context(execution_id=obslog.new_id(), request_id="r-1", trace_id="t-1"):
        log.info("order.received", order_id=7, message="an order arrived", tags=["a", "b", "a"])
        with log.operation("validate", phase="rules") as op:
            op.set(rules=3)
        try:
            with log.operation("checkout"), log.operation("charge"):
                log.debug("gateway.call", attempt=1, tags={"x", "y"})
                raise TimeoutError("gateway timed out")
        except TimeoutError as exc:
            log.error(
                "order.failed",
                error=exc,
                error_code="GW_TIMEOUT",
                hint=hint(category="timeout", retryable=True),
            )
    log.warning("unscoped.event", ratio=float("nan"), span_id="s-1")
    # Awkward input must still produce a conforming record (API-019).
    log.error("mapping.error", error={"type": "RateLimited", "retry_after": 5, "code": 429})
    log.error("partial.error", error={"detail": "neither type nor message"})
    log.error("plain.error", error="disk is full", tags=["x", "x"])
    log.info("lazy.failed", value=obslog.lazy(lambda: 1 / 0))


def test_published_schemas_are_themselves_valid() -> None:
    for name in NAMES:
        jsonschema.Draft202012Validator.check_schema(_load(name))


def test_emitted_records_conform_to_the_record_schema(validators: dict[str, object]) -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], capture_caller=True)
    _scenario(provider.get_logger("svc"))

    assert len(sink.records) >= 11
    assert all(record.caller is not None for record in sink.records)
    for record in sink.records:
        line = obslog.formats.json().format(record)
        assert _violations(validators["record"], json.loads(line)) == [], record.event
        # ... and what the reader rebuilds from the stored line conforms as well.
        rebuilt = obslog.formats.json().format(Record.from_dict(json.loads(line)))
        assert rebuilt == line


def test_bundle_conforms_to_the_bundle_schema(validators: dict[str, object]) -> None:
    sink = BundleSink()
    _scenario(obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("svc"))

    assert _violations(validators["bundle"], json.loads(sink.to_json())) == []


def test_incidents_conform_to_the_incident_schema(validators: dict[str, object]) -> None:
    incidents: list[Incident] = []
    recorder = FlightRecorder(on_incident=incidents.append, dedup_interval=0)
    _scenario(obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("svc"))
    recorder.flush()  # settle: every incident is now present in both of its forms
    manual = recorder.snapshot()
    assert manual is not None
    incidents.append(manual)  # a snapshot of everything: several trees, no trigger

    assert {incident.final for incident in incidents} == {False, True}
    assert any(json.loads(incident.to_json())["error_codes"] for incident in incidents)
    for incident in incidents:
        document = json.loads(incident.to_json())
        assert _violations(validators["incident"], document) == [], incident.fingerprint


def test_record_dataclass_and_schema_declare_the_same_fields() -> None:
    declared = set(_load("record")["properties"])  # type: ignore[arg-type]
    assert {f.name for f in dataclasses.fields(Record)} == declared


def test_version_constants_match_the_published_schemas() -> None:
    def examples(name: str, key: str) -> list[str]:
        return _load(name)["properties"][key]["examples"]  # type: ignore[index,no-any-return]

    assert examples("record", "schema_version") == [SCHEMA_VERSION]
    assert examples("bundle", "bundle_version") == [BUNDLE_SCHEMA_VERSION]
    assert examples("incident", "incident_version") == [INCIDENT_SCHEMA_VERSION]
