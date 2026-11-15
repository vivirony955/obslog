"""Flight recorder tests (PRODUCT.md §13.1, DIAG-009..014).

Covers the live/retained split, tail-triggered release, incident documents and their
two deliveries, the bounds that keep the recorder safe under load, failure isolation,
and concurrency.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import threading
import weakref
from dataclasses import dataclass, field
from pathlib import Path

import pytest

import obslog
from obslog.core.record import Record
from obslog.diagnostics import (
    INCIDENT_SCHEMA_VERSION,
    FlightRecorder,
    Incident,
    IncidentDirectory,
)
from obslog.diagnostics.recorder import _settle_at_exit
from obslog.processors import Redact
from obslog.sinks import Pipeline
from obslog.testing import FrozenClock, MemorySink, SequentialIds

SECOND = 1_000_000_000


@dataclass
class Rig:
    """A recorder wired to a deterministic provider, with everything observable."""

    log: obslog.Logger
    live: MemorySink
    recorder: FlightRecorder
    clock: FrozenClock
    deliveries: list[Incident] = field(default_factory=list)

    def shipped(self) -> list[str]:
        return [record.event for record in self.live.records]

    @property
    def incidents(self) -> list[Incident]:
        """Each incident as first delivered: the evidence as of its trigger."""
        first: dict[str, Incident] = {}
        for delivery in self.deliveries:
            first.setdefault(delivery.incident_id, delivery)
        return list(first.values())

    @property
    def finals(self) -> list[Incident]:
        return [delivery for delivery in self.deliveries if delivery.final]


def _rig(**options: object) -> Rig:
    live = MemorySink()
    deliveries: list[Incident] = []
    clock = FrozenClock()
    options.setdefault("on_incident", deliveries.append)
    options.setdefault("id_generator", SequentialIds(prefix="inc-"))
    recorder = FlightRecorder(live, **options)  # type: ignore[arg-type]
    provider = obslog.Telemetry(
        level="TRACE", sinks=[recorder], clock=clock, id_generator=SequentialIds()
    )
    return Rig(provider.get_logger("app"), live, recorder, clock, deliveries)


def _fail_inside(log: obslog.Logger, *operations: str, error: Exception) -> None:
    """Raise ``error`` inside nested operation scopes (outermost first)."""
    with contextlib.ExitStack() as stack:
        for name in operations:
            stack.enter_context(log.operation(name))
        raise error


def _events(incident: Incident) -> list[str]:
    return [record.event for record in incident.records]


# -- live stream vs retained detail ----------------------------------------


def test_healthy_execution_ships_only_the_live_level() -> None:
    rig = _rig()
    with obslog.context(execution_id="req"):
        rig.log.trace("noise")
        rig.log.debug("cart.loaded")
        rig.log.info("order.received")

    assert rig.shipped() == ["order.received"]
    assert rig.deliveries == []
    assert rig.recorder.stats()["buffered"] == 3  # everything is retained


def test_failure_releases_retained_detail_ahead_of_the_trigger() -> None:
    rig = _rig()
    with obslog.context(execution_id="req"):
        rig.log.debug("a")
        rig.log.info("b")  # at the live level: shipped as it happens
        rig.log.debug("c")
        rig.log.error("boom")

    # "b" went out live; the retained detail then follows in emission order, and the
    # trigger record comes last.
    assert rig.shipped() == ["b", "a", "c", "boom"]
    assert rig.recorder.stats()["released"] == 2


def test_release_is_scoped_to_the_failing_execution_tree() -> None:
    rig = _rig()
    with obslog.context(execution_id="healthy"):
        rig.log.debug("healthy.detail")
    with obslog.context(execution_id="failing"):
        rig.log.debug("failing.detail")
        rig.log.error("boom")
    with obslog.context(execution_id="healthy"):
        rig.log.debug("healthy.more")

    assert rig.shipped() == ["failing.detail", "boom"]


def test_triggered_tree_stays_verbose_until_linger_expires() -> None:
    rig = _rig(linger=5.0)
    with obslog.context(execution_id="req"):
        rig.log.error("boom")
        rig.log.debug("aftermath")  # inside the window: shipped as it happens
        rig.clock.advance(monotonic_ns=6 * SECOND)
        rig.log.debug("much.later")  # window over: retained again

    assert rig.shipped() == ["boom", "aftermath"]


def test_a_record_is_never_shipped_twice() -> None:
    rig = _rig(linger=1.0)
    with obslog.context(execution_id="req"):
        rig.log.debug("a")
        rig.log.error("first")
        rig.clock.advance(monotonic_ns=2 * SECOND)
        rig.log.debug("b")
        rig.log.error("second")  # releases only what the first release did not

    assert rig.shipped() == ["a", "first", "b", "second"]
    assert len({id(record) for record in rig.live.records}) == len(rig.live.records)


def test_unscoped_records_share_one_group() -> None:
    rig = _rig()
    rig.log.debug("startup.detail")
    rig.log.error("startup.failed")

    assert rig.shipped() == ["startup.detail", "startup.failed"]
    document = rig.incidents[0].to_dict()
    assert document["root"] is None
    assert document["path"] == [None]
    assert [node["execution_id"] for node in document["executions"]] == [None]


def test_recorder_without_a_downstream_sink_only_raises_incidents() -> None:
    incidents: list[Incident] = []
    recorder = FlightRecorder(on_incident=incidents.append)
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    log.debug("detail")
    log.error("boom")

    assert _events(incidents[0]) == ["detail", "boom"]
    assert recorder.stats()["forwarded"] == 0
    recorder.flush()  # nothing downstream to flush or close
    recorder.close()


# -- incidents: two deliveries under one id --------------------------------


def test_incident_is_delivered_at_the_trigger_and_again_when_it_settles() -> None:
    rig = _rig()
    with obslog.context(execution_id="req"):
        rig.log.debug("cart.loaded")
        try:
            _fail_inside(rig.log, "checkout", "charge", error=TimeoutError("late"))
        except TimeoutError as exc:
            # The application's own error record, with its stable code, comes last.
            rig.log.error("order.failed", error=exc, error_code="GATEWAY_TIMEOUT")

    # Durable the moment it triggers: this much survives even if the process dies now.
    [first] = rig.deliveries
    assert not first.final
    assert _events(first) == ["cart.loaded", "charge"]
    assert first.to_dict()["error_codes"] == []
    assert rig.recorder.stats()["open"] == 1

    rig.recorder.flush()  # the tree settles
    first, final = rig.deliveries
    assert final.final
    assert final.incident_id == first.incident_id
    assert final.fingerprint == first.fingerprint == "charge:TimeoutError"
    assert final.records[: len(first.records)] == first.records  # it only ever adds
    assert _events(final) == ["cart.loaded", "charge", "checkout", "order.failed"]
    assert final.trigger is first.trigger

    document = final.to_dict()
    assert document["final"] is True
    assert document["error_codes"] == ["GATEWAY_TIMEOUT"]  # the AI join key (DIAG-003)
    assert document["path"] == ["req", "id-1", "id-2"]  # now linked through "checkout"
    assert rig.recorder.stats()["open"] == 0

    rig.recorder.flush()  # nothing left to settle
    assert len(rig.deliveries) == 2


def test_incident_settles_when_its_root_operation_completes() -> None:
    rig = _rig()

    def job() -> None:
        with rig.log.operation("job"):
            rig.log.debug("job.started")
            _fail_inside(rig.log, "step", error=ValueError("bad row"))

    with pytest.raises(ValueError):
        job()

    first, final = rig.deliveries  # no flush and no waiting: the root scope ended
    assert (first.final, final.final) == (False, True)
    assert _events(first) == ["job.started", "step"]
    assert _events(final) == ["job.started", "step", "job"]
    [root] = final.to_dict()["executions"]
    assert (root["operation"], root["status"]) == ("job", "error")
    assert rig.recorder.stats()["open"] == 0


def test_incident_settles_once_the_linger_window_has_passed() -> None:
    rig = _rig(linger=5.0)
    with obslog.context(execution_id="req"):
        rig.log.error("boom")
        rig.log.info("aftermath")
    assert len(rig.deliveries) == 1

    rig.clock.advance(monotonic_ns=6 * SECOND)
    with obslog.context(execution_id="unrelated"):
        rig.log.info("any.later.record")  # whichever record comes next settles it

    _first, final = rig.deliveries
    assert final.final
    assert _events(final) == ["boom", "aftermath"]


def test_a_failing_root_operation_is_final_at_once() -> None:
    rig = _rig()
    with pytest.raises(KeyError), rig.log.operation("job"):
        raise KeyError("missing")

    [only] = rig.deliveries  # the trigger is the root's completion: nothing can follow
    assert only.final
    assert rig.recorder.stats()["open"] == 0


def test_linger_zero_delivers_each_incident_once() -> None:
    rig = _rig(linger=0)
    with obslog.context(execution_id="req"):
        rig.log.error("boom")
        rig.log.info("not.collected")

    [only] = rig.deliveries
    assert only.final
    rig.recorder.flush()
    assert len(rig.deliveries) == 1


def test_aftermath_is_bounded_and_what_does_not_fit_is_reported() -> None:
    rig = _rig(max_incident_records=8)
    with obslog.context(execution_id="req"):
        for n in range(10):
            rig.log.debug("before", n=n)
        rig.log.error("boom")
        for n in range(5):
            rig.log.info("after", n=n)
    rig.recorder.flush()

    first, final = rig.deliveries
    # A quarter of the budget is held back for what follows the trigger.
    assert _events(first) == ["before"] * 5 + ["boom"]
    assert first.truncated == 5
    assert [record.metadata for record in final.records[6:]] == [{"n": 0}, {"n": 1}]
    assert len(final.records) == 8
    assert final.truncated == 5 + 3  # the three "after" records that did not fit


def test_an_incident_settled_early_is_not_delivered_again_at_its_deadline() -> None:
    rig = _rig(linger=5.0)

    def job() -> None:
        with rig.log.operation("job"):
            _fail_inside(rig.log, "step", error=ValueError("bad row"))

    with pytest.raises(ValueError):
        job()
    assert [delivery.final for delivery in rig.deliveries] == [False, True]

    rig.clock.advance(monotonic_ns=6 * SECOND)  # its original deadline passes
    rig.log.info("later")
    rig.recorder.flush()
    assert len(rig.deliveries) == 2


def test_open_incidents_are_settled_at_interpreter_exit() -> None:
    rig = _rig()
    with obslog.context(execution_id="req"):
        rig.log.error("boom")

    _settle_at_exit(weakref.ref(rig.recorder))  # what the atexit hook runs
    assert [delivery.final for delivery in rig.deliveries] == [False, True]

    gone = weakref.ref(FlightRecorder())
    gc.collect()
    _settle_at_exit(gone)  # a recorder that no longer exists is not a problem


def test_one_failure_propagating_through_nested_scopes_is_one_incident() -> None:
    rig = _rig()
    with pytest.raises(TimeoutError), obslog.context(execution_id="req"):
        _fail_inside(rig.log, "outer", "inner", error=TimeoutError("late"))

    assert len(rig.incidents) == 1
    assert rig.incidents[0].fingerprint == "inner:TimeoutError"
    stats = rig.recorder.stats()
    assert (stats["triggers"], stats["coalesced"], stats["incidents"]) == (2, 1, 1)
    # Both completion records still reach the live stream.
    assert rig.shipped() == ["inner", "outer"]


# -- the incident document -------------------------------------------------


def test_incident_covers_the_whole_tree_through_a_scope_that_has_not_emitted() -> None:
    # "checkout" logs nothing before the failure, so no record links it to the request.
    # root_execution still groups the request's own evidence with the failing scope.
    rig = _rig()

    def request() -> None:
        with obslog.context(execution_id="req"):
            rig.log.info("request.received", order=7)
            _fail_inside(rig.log, "checkout", "charge", error=TimeoutError("late"))

    with pytest.raises(TimeoutError):
        request()

    incident = rig.incidents[0]
    assert _events(incident) == ["request.received", "charge"]
    assert incident.root == "req"

    document = incident.to_dict()
    request_node, in_flight = document["executions"]
    assert (request_node["execution_id"], request_node["status"], request_node["records"]) == (
        "req",
        "open",
        [0],
    )
    # The silent scope appears as a record-less node still in flight, holding the failure.
    assert (in_flight["execution_id"], in_flight["status"], in_flight["records"]) == (
        "id-1",
        "open",
        [],
    )
    [charge] = in_flight["children"]
    assert (charge["operation"], charge["status"], charge["records"]) == ("charge", "error", [1])
    assert document["path"] == ["id-1", "id-2"]

    # Once the tree has settled the scope has reported in, and the outline is one tree.
    rig.recorder.flush()
    [settled_root] = rig.finals[0].to_dict()["executions"]
    [checkout] = settled_root["children"]
    assert (checkout["operation"], checkout["status"]) == ("checkout", "error")
    assert [child["operation"] for child in checkout["children"]] == ["charge"]


def test_incident_document_outline_statuses_and_indices() -> None:
    rig = _rig()

    def request() -> None:
        with obslog.context(execution_id="req"):
            rig.log.info("request.received")
            with rig.log.operation("validate"):
                rig.log.debug("rules.loaded")
            with rig.log.operation("charge"):
                rig.log.debug("gateway.call")
                raise ValueError("declined")

    with pytest.raises(ValueError):
        request()

    incident = rig.incidents[0]
    document = incident.to_dict()
    assert document["incident_version"] == INCIDENT_SCHEMA_VERSION
    assert document["incident_id"] == "inc-1"
    assert document["fingerprint"] == "charge:ValueError"
    assert document["final"] is False
    assert document["root"] == "req"
    assert document["error_codes"] == []
    assert [record["event"] for record in document["records"]] == [
        "request.received",
        "rules.loaded",
        "validate",
        "gateway.call",
        "charge",
    ]
    assert document["trigger"] == 4
    assert incident.trigger is incident.records[4]
    assert document["path"] == ["req", "id-2"]
    assert document["stats"] == {
        "record_count": 5,
        "execution_count": 3,
        "truncated": 0,
        "suppressed": 0,
    }

    [request_node] = document["executions"]
    assert (request_node["status"], request_node["records"]) == ("open", [0])  # in flight
    validate, charge = request_node["children"]
    assert (validate["operation"], validate["status"], validate["records"]) == (
        "validate",
        "ok",
        [1, 2],
    )
    assert (charge["operation"], charge["status"], charge["records"]) == ("charge", "error", [3, 4])
    assert charge["duration_ns"] == 0  # frozen clock


def test_incident_states_the_resource_once() -> None:
    rig = _rig()
    with obslog.context(execution_id="req"):
        rig.log.debug("detail")
        rig.log.error("boom")

    document = rig.incidents[0].to_dict()
    assert "host.name" in document["resource"]
    assert all("resource" not in record for record in document["records"])


def test_incident_keeps_a_resource_that_differs_from_the_hoisted_one() -> None:
    def one(service: str) -> object:
        sink = MemorySink()
        provider = obslog.Telemetry(level="TRACE", sinks=[sink], resource={"service.name": service})
        provider.get_logger("app").info("evt")
        return sink.records[0]

    incident = Incident(incident_id="x", fingerprint="f", records=(one("a"), one("b")))  # type: ignore[arg-type]
    document = incident.to_dict()
    assert document["resource"] == {"service.name": "a"}
    assert "resource" not in document["records"][0]
    assert document["records"][1]["resource"] == {"service.name": "b"}
    assert document["path"] == []  # no trigger: a hand-built or manual incident
    assert document["final"] is True


def test_incident_json_is_deterministic_and_smaller_than_the_classic_bundle() -> None:
    rig = _rig()

    def request() -> None:
        with obslog.context(execution_id="req"):
            for step in range(20):
                with rig.log.operation("step"):
                    rig.log.debug("work", n=step)
            _fail_inside(rig.log, "last", error=ValueError("x"))

    with pytest.raises(ValueError):
        request()

    incident = rig.incidents[0]
    text = incident.to_json()
    assert text == incident.to_json()
    assert json.loads(text)["stats"]["record_count"] == 41
    assert json.loads(incident.to_json(indent=2)) == json.loads(text)

    bundle = incident.bundle()  # the same evidence as a DIAG-006 bundle
    assert bundle["record_count"] == 41
    assert len(text) < 0.6 * len(json.dumps(bundle, default=repr, separators=(",", ":")))


def _hand_made(
    event: str,
    execution_id: str | None,
    *,
    parent: str | None = None,
    operation: str | None = None,
    level: obslog.Level = obslog.Level.INFO,
) -> Record:
    """A record built without a Logger, as another producer or a replay might."""
    return Record(
        schema_version="1.1",
        timestamp="2026-01-01T00:00:00+00:00",
        event=event,
        level=level.name,
        severity_number=int(level),
        severity_text=level.name,
        execution_id=execution_id,
        parent_execution=parent,
        operation=operation,
    )


def test_incident_outline_learns_links_from_later_records() -> None:
    records = (
        _hand_made("a.first", "a"),  # neither parent nor operation known yet
        _hand_made("a.second", "a", parent="root", operation="work"),
    )
    document = Incident(incident_id="x", fingerprint="f", records=records).to_dict()

    [root] = document["executions"]
    assert (root["execution_id"], root["records"]) == ("root", [])  # yet to emit
    [a] = root["children"]
    assert (a["operation"], a["parent_execution"], a["records"]) == ("work", "root", [0, 1])
    assert document["resource"] is None  # none of the records carried one


def test_incident_outline_cuts_a_cycle_instead_of_losing_it() -> None:
    # Links made by hand can be wrong. A cycle has no root; it must not make the
    # executions disappear from the outline, nor loop for ever.
    records = (
        _hand_made("a.only", "a", parent="b"),
        _hand_made("b.only", "b", parent="a"),
        _hand_made("c.only", "c", parent="a"),
    )
    incident = Incident(incident_id="x", fingerprint="f", records=records, trigger_index=1)
    document = incident.to_dict()

    [a] = document["executions"]  # the cycle is cut at the first execution met
    assert a["execution_id"] == "a"
    assert sorted(child["execution_id"] for child in a["children"]) == ["b", "c"]
    assert document["path"] == ["a", "b"]
    assert document["stats"]["execution_count"] == 3
    json.loads(incident.to_json())


# -- storm safety ----------------------------------------------------------


def test_same_fingerprint_is_deduplicated_and_the_count_is_reported() -> None:
    rig = _rig(dedup_interval=60.0)
    for attempt in range(4):
        with obslog.context(execution_id=f"req-{attempt}"):
            rig.log.error("db.query.failed", error_code="DB_TIMEOUT")
    assert len(rig.incidents) == 1

    with obslog.context(execution_id="other"):  # a different failure is not held back
        rig.log.error("cache.failed", error_code="CACHE_DOWN")
    assert len(rig.incidents) == 2

    rig.clock.advance(monotonic_ns=61 * SECOND)
    with obslog.context(execution_id="req-late"):
        rig.log.error("db.query.failed", error_code="DB_TIMEOUT")

    assert len(rig.incidents) == 3
    assert rig.incidents[2].suppressed == 3  # how often it recurred in between
    assert rig.incidents[2].to_dict()["stats"]["suppressed"] == 3
    assert len(rig.live.records) == 6  # de-duplication never touches the live stream


def test_global_rate_limit_caps_incidents_per_minute() -> None:
    rig = _rig(max_incidents_per_minute=2)
    for n in range(5):
        with obslog.context(execution_id=f"req-{n}"):
            rig.log.error(f"event.{n}")  # five distinct fingerprints

    assert len(rig.incidents) == 2
    assert rig.recorder.stats()["suppressed"] == 3

    rig.clock.advance(monotonic_ns=61 * SECOND)
    with obslog.context(execution_id="req-next"):
        rig.log.error("event.4")
    assert len(rig.incidents) == 3
    assert rig.incidents[2].suppressed == 1


def test_custom_fingerprint_controls_grouping() -> None:
    rig = _rig(fingerprint=lambda record: "any-failure")
    for n in range(3):
        with obslog.context(execution_id=f"req-{n}"):
            rig.log.error(f"event.{n}")

    assert [incident.fingerprint for incident in rig.incidents] == ["any-failure"]


def test_predicate_trigger_captures_slow_operations() -> None:
    rig = _rig(trigger=lambda record: (record.duration_ns or 0) >= 2 * SECOND)
    with obslog.context(execution_id="fast"), rig.log.operation("lookup"):
        rig.log.debug("cache.hit")
    with obslog.context(execution_id="slow"), rig.log.operation("lookup"):
        rig.log.debug("cache.miss")
        rig.clock.advance(monotonic_ns=3 * SECOND)
    rig.log.error("an.error.alone.does.not.trigger.this.recorder")

    assert [incident.root for incident in rig.incidents] == ["slow"]
    assert rig.incidents[0].fingerprint == "lookup"
    assert rig.shipped()[:3] == ["lookup", "cache.miss", "lookup"]


def test_snapshot_returns_retained_evidence_on_demand() -> None:
    rig = _rig()
    assert rig.recorder.snapshot() is None  # nothing retained yet

    with obslog.context(execution_id="a"):
        rig.log.debug("a.one")
        with rig.log.operation("child"):
            rig.log.debug("a.child")
    with obslog.context(execution_id="b"):
        rig.log.debug("b.one")

    one = rig.recorder.snapshot("a", reason="support-request")
    assert one is not None
    assert _events(one) == ["a.one", "a.child", "child"]
    assert (one.fingerprint, one.trigger, one.root, one.final) == (
        "support-request",
        None,
        "a",
        True,
    )
    assert one.to_dict()["trigger"] is None

    nested = rig.recorder.snapshot(one.records[1].execution_id)  # any execution in the tree
    assert nested is not None and nested.root == "a"

    everything = rig.recorder.snapshot()
    assert everything is not None
    assert _events(everything) == ["a.one", "a.child", "child", "b.one"]
    assert everything.root is None

    assert rig.recorder.snapshot("missing") is None
    assert rig.deliveries == []  # a snapshot is returned, never delivered


# -- bounds ----------------------------------------------------------------


def test_per_tree_limit_drops_oldest_and_reports_truncation() -> None:
    rig = _rig(max_records_per_tree=3)
    with obslog.context(execution_id="req"):
        for n in range(5):
            rig.log.debug("step", n=n)
        rig.log.error("boom")

    incident = rig.incidents[0]
    assert [record.metadata for record in incident.records[:-1]] == [{"n": 3}, {"n": 4}]
    assert incident.truncated == 3  # the evidence says it is incomplete
    assert rig.recorder.stats()["dropped"] == 3


def test_total_limit_evicts_the_least_recently_active_tree() -> None:
    rig = _rig(max_records=4)
    for name in ("old", "mid", "new"):
        with obslog.context(execution_id=name):
            rig.log.debug("a")
            rig.log.debug("b")
    stats = rig.recorder.stats()
    assert (stats["buffered"], stats["trees"], stats["dropped"]) == (4, 2, 2)

    with obslog.context(execution_id="old"):
        rig.log.error("boom")
    assert rig.shipped() == ["boom"]  # "old"'s detail had been evicted


def test_activity_keeps_a_tree_from_being_evicted() -> None:
    rig = _rig(max_records=4)
    with obslog.context(execution_id="a"):
        rig.log.debug("a.1")
        rig.log.debug("a.2")
    with obslog.context(execution_id="b"):
        rig.log.debug("b.1")
    with obslog.context(execution_id="a"):
        rig.log.debug("a.3")  # refreshes "a"
    with obslog.context(execution_id="c"):
        rig.log.debug("c.1")  # over the limit: "b" is now the stalest
    with obslog.context(execution_id="a"):
        rig.log.error("boom")

    assert rig.shipped() == ["a.1", "a.2", "a.3", "boom"]


def test_buffer_never_exceeds_max_records() -> None:
    rig = _rig(max_records=50, max_records_per_tree=20)
    for n in range(500):
        with obslog.context(execution_id=f"req-{n % 37}"):
            rig.log.debug("detail", n=n)
        assert rig.recorder.stats()["buffered"] <= 50


def test_incident_budget_keeps_the_failing_path_then_the_most_recent() -> None:
    rig = _rig(max_incident_records=8)  # six for the evidence up to the trigger

    def request() -> None:
        with obslog.context(execution_id="req"):
            rig.log.info("request.received")  # the root: on the failing path
            for n in range(3):
                with rig.log.operation("sibling"):  # finished, unrelated branches
                    rig.log.debug("sibling.work", n=n)
            with rig.log.operation("failing"):
                rig.log.debug("failing.work")
                raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        request()

    incident = rig.incidents[0]
    assert _events(incident) == [
        "request.received",  # the failing path is kept whole ...
        "sibling",  # ... then the most recent records off it fill what is left
        "sibling.work",
        "sibling",
        "failing.work",
        "failing",
    ]
    assert incident.records[2].metadata == {"n": 2}
    assert incident.trigger_index == 5
    assert incident.truncated == 3


def test_incident_budget_keeps_scopes_nested_under_the_failing_one() -> None:
    rig = _rig(max_incident_records=8)

    def request() -> None:
        with obslog.context(execution_id="req"):
            for n in range(4):
                with rig.log.operation("sibling"):
                    rig.log.debug("sibling.work", n=n)
            with rig.log.operation("failing"):
                with rig.log.operation("nested"):  # finished, but part of what failed
                    rig.log.debug("nested.work")
                raise RuntimeError("x")

    with pytest.raises(RuntimeError):
        request()

    assert _events(rig.incidents[0]) == [
        "sibling",
        "sibling.work",
        "sibling",
        "nested.work",  # everything under the failing scope is kept ...
        "nested",
        "failing",  # ... ahead of older records from unrelated branches
    ]


def test_fingerprint_table_is_bounded() -> None:
    rig = _rig(linger=0)
    for n in range(1100):
        rig.log.error(f"event.{n}")  # more distinct fingerprints than are tracked

    assert len(rig.recorder._fingerprints) == 1024


def test_release_works_without_incident_handlers() -> None:
    live = MemorySink()
    recorder = FlightRecorder(live)
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    log.debug("detail")
    log.error("boom")

    assert [record.event for record in live.records] == ["detail", "boom"]
    assert recorder.stats()["incidents"] == 0


def test_records_without_a_monotonic_timestamp_fall_back_to_the_system_clock() -> None:
    live = MemorySink()
    incidents: list[Incident] = []
    recorder = FlightRecorder(live, on_incident=incidents.append)
    recorder.emit(_hand_made("detail", "a", level=obslog.Level.DEBUG))
    recorder.emit(_hand_made("boom", "a", level=obslog.Level.ERROR))

    assert [record.event for record in live.records] == ["detail", "boom"]
    assert _events(incidents[0]) == ["detail", "boom"]


# -- failure isolation -----------------------------------------------------


def test_a_failing_trigger_predicate_is_isolated(capsys: pytest.CaptureFixture[str]) -> None:
    def explode(record: object) -> bool:
        raise RuntimeError("bad predicate")

    rig = _rig(trigger=explode)
    rig.log.info("still.delivered")

    assert rig.shipped() == ["still.delivered"]
    assert "flight recorder trigger failed" in capsys.readouterr().err


def test_a_failing_fingerprint_falls_back_to_the_default(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rig = _rig(fingerprint=lambda record: str(1 / 0))
    rig.log.error("boom", error_code="E1")

    assert rig.incidents[0].fingerprint == "boom:E1"
    assert "flight recorder fingerprint failed" in capsys.readouterr().err


def test_a_failing_incident_handler_is_isolated(capsys: pytest.CaptureFixture[str]) -> None:
    delivered: list[Incident] = []

    def disk_full(incident: Incident) -> None:
        raise OSError("disk full")

    rig = _rig(on_incident=[disk_full, delivered.append])
    rig.log.error("boom")  # must not raise

    assert len(delivered) == 1  # later handlers still run
    assert rig.shipped() == ["boom"]  # the live path is unaffected
    assert rig.recorder.stats()["handler_errors"] == 1
    assert "incident handler function failed: OSError: disk full" in capsys.readouterr().err


def test_incident_is_delivered_even_when_the_live_sink_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class ShipperDown:
        def emit(self, record: object) -> None:
            raise ConnectionError("log shipper down")

    incidents: list[Incident] = []
    recorder = FlightRecorder(ShipperDown(), on_incident=incidents.append)
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    log.debug("detail")
    log.error("boom")  # must not raise (NFR-MAINT-004)

    # Exactly when the log pipeline is down, the black box still has the evidence.
    assert _events(incidents[0]) == ["detail", "boom"]
    assert "sink FlightRecorder failed: ConnectionError" in capsys.readouterr().err


def test_a_handler_that_logs_does_not_retrigger() -> None:
    seen: list[Incident] = []
    recorder = FlightRecorder(
        on_incident=lambda incident: (seen.append(incident), log.error("upload.failed")),
        linger=0,
        dedup_interval=0,
    )
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    log.error("boom")

    assert len(seen) == 1  # without the guard this would recurse without end


def test_processors_run_in_front_so_retained_evidence_is_already_redacted() -> None:
    live = MemorySink()
    incidents: list[Incident] = []
    recorder = FlightRecorder(live, on_incident=incidents.append)
    provider = obslog.Telemetry(level="DEBUG", sinks=[recorder], processors=[Redact(["card"])])
    log = provider.get_logger("app")
    with obslog.context(execution_id="req"):
        log.debug("gateway.call", card="4111-1111-1111-1111")
        log.error("charge.failed")

    assert "4111" not in incidents[0].to_json()
    assert all("4111" not in obslog.formats.json().format(record) for record in live.records)
    assert live.records[0].metadata == {"card": "***"}


def test_flush_and_close_reach_the_downstream_sink() -> None:
    calls: list[str] = []

    class Downstream:
        def emit(self, record: object) -> None: ...

        def flush(self) -> None:
            calls.append("flush")

        def close(self) -> None:
            calls.append("close")

    recorder = FlightRecorder(Downstream())
    Pipeline([], recorder).flush()  # as composed by the provider
    recorder.close()
    assert calls == ["flush", "close"]


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"max_records": 0}, "max_records"),
        ({"max_records_per_tree": 0}, "max_records_per_tree"),
        ({"max_incident_records": 0}, "max_incident_records"),
        ({"max_incidents_per_minute": 0}, "max_incidents_per_minute"),
        ({"linger": -1}, "linger"),
        ({"dedup_interval": -1}, "dedup_interval"),
        ({"live_level": "LOUD"}, "unknown level"),
        ({"trigger": "LOUD"}, "unknown level"),
    ],
)
def test_invalid_arguments_fail_fast(options: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        FlightRecorder(**options)  # type: ignore[arg-type]


def test_levels_accept_names_members_and_raw_thresholds() -> None:
    live = MemorySink()
    recorder = FlightRecorder(live, live_level=obslog.Level.WARNING, trigger=25)
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    log.info("retained")
    log.warning("shipped")
    log.critical("above.every.level.so.never.a.trigger")

    assert [record.event for record in live.records] == [
        "shipped",
        "above.every.level.so.never.a.trigger",
    ]
    assert recorder.stats()["triggers"] == 0


# -- concurrency -----------------------------------------------------------


def test_concurrent_emitters_ship_each_record_at_most_once() -> None:
    live = MemorySink()
    deliveries: list[Incident] = []
    recorder = FlightRecorder(
        live, on_incident=deliveries.append, dedup_interval=0, max_incidents_per_minute=10_000
    )
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    workers, requests = 8, 50

    def work(worker: int) -> None:
        for n in range(requests):
            with obslog.context(execution_id=f"w{worker}-{n}"):
                log.debug("detail")
                log.info("progress")
                if n % 5 == 0:
                    log.error("boom")

    threads = [threading.Thread(target=work, args=(worker,)) for worker in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    recorder.flush()

    shipped = live.records
    assert len({id(record) for record in shipped}) == len(shipped)  # nothing twice
    assert sum(record.event == "progress" for record in shipped) == workers * requests
    failed = {record.execution_id for record in shipped if record.event == "boom"}
    assert len(failed) == workers * requests // 5
    # Detail reached the stream for the executions that failed, and only for those.
    assert {record.execution_id for record in shipped if record.event == "detail"} == failed

    # Every incident was delivered exactly twice, and both times for one execution.
    first = [delivery for delivery in deliveries if not delivery.final]
    final = [delivery for delivery in deliveries if delivery.final]
    assert len(first) == len(final) == len(failed)
    assert {incident.incident_id for incident in first} == {i.incident_id for i in final}
    for incident in deliveries:
        assert _events(incident) == ["detail", "progress", "boom"]
        assert len({record.execution_id for record in incident.records}) == 1


def test_concurrent_async_tasks_are_isolated() -> None:
    rig = _rig()

    async def request(name: str, *, fail: bool) -> None:
        with obslog.context(execution_id=name):
            rig.log.debug("detail")
            await asyncio.sleep(0)  # interleave the two requests
            if fail:
                rig.log.error("boom")

    async def main() -> None:
        await asyncio.gather(request("good", fail=False), request("bad", fail=True))

    asyncio.run(main())
    assert [(record.execution_id, record.event) for record in rig.live.records] == [
        ("bad", "detail"),
        ("bad", "boom"),
    ]


def test_a_forked_child_starts_clean() -> None:
    rig = _rig()
    rig.log.debug("parent.detail")
    rig.log.error("parent.boom")  # leaves an incident open in the parent
    parent_lock = rig.recorder._lock

    rig.recorder._reset_after_fork()  # what the fork hook runs in the child

    assert rig.recorder._lock is not parent_lock
    stats = rig.recorder.stats()
    assert (stats["buffered"], stats["open"]) == (0, 0)
    rig.log.error("child.boom")
    assert _events(rig.incidents[-1]) == ["child.boom"]


# -- IncidentDirectory -----------------------------------------------------


def test_incident_directory_writes_one_bounded_file_per_incident(tmp_path: Path) -> None:
    directory = IncidentDirectory(tmp_path / "incidents", max_files=2, indent=2)
    rig = _rig(on_incident=directory, linger=0, dedup_interval=0)
    for n in range(3):
        with obslog.context(execution_id=f"req-{n}"):
            rig.log.error("boom", n=n)

    assert directory.path == tmp_path / "incidents"
    # Bounded: the oldest incident was removed, and no temporary file is left behind.
    assert sorted(path.name for path in directory.path.iterdir()) == ["inc-2.json", "inc-3.json"]
    document = json.loads((directory.path / "inc-3.json").read_text(encoding="utf-8"))
    assert document["incident_id"] == "inc-3"
    assert document["records"][0]["metadata"] == {"n": 2}


def test_incident_directory_final_delivery_replaces_the_first(tmp_path: Path) -> None:
    directory = IncidentDirectory(tmp_path)
    rig = _rig(on_incident=directory)
    with obslog.context(execution_id="req"):
        rig.log.error("boom")
        rig.log.info("aftermath")

    [path] = tmp_path.iterdir()
    assert json.loads(path.read_text(encoding="utf-8"))["final"] is False

    rig.recorder.flush()
    [path] = tmp_path.iterdir()  # still one file: the same incident, now complete
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["final"] is True
    assert [record["event"] for record in document["records"]] == ["boom", "aftermath"]


def test_incident_directory_never_lets_an_id_choose_the_location(tmp_path: Path) -> None:
    directory = IncidentDirectory(tmp_path / "out")
    directory(Incident(incident_id="../../evil", fingerprint="f", records=()))
    directory(Incident(incident_id="", fingerprint="f", records=()))

    assert sorted(path.name for path in directory.path.iterdir()) == [
        "______evil.json",
        "incident.json",
    ]
    assert [path.name for path in tmp_path.iterdir()] == ["out"]  # nothing escaped


def test_incident_directory_rejects_a_non_positive_bound(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="max_files"):
        IncidentDirectory(tmp_path, max_files=0)
