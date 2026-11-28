"""Property-based tests (PRODUCT.md FR-023).

FR-023 requires property tests for formatter/processor round-trips and for
"redaction never leaks". These state the invariants and let Hypothesis look for
counter-examples: serialization is always strict and deterministic, the JSON formatter
round-trips application data, a denylisted key never survives redaction, and the flight
recorder keeps its guarantees over arbitrary interleavings of executions.
"""

from __future__ import annotations

import copy
import json
import string

import pytest

import obslog
from obslog.core import jsonsafe
from obslog.core.record import Record
from obslog.diagnostics import FlightRecorder, Incident
from obslog.processors import Redact
from obslog.testing import FrozenClock, MemorySink, SequentialIds

hypothesis = pytest.importorskip("hypothesis")
st = hypothesis.strategies
given = hypothesis.given
settings = hypothesis.settings(max_examples=150, deadline=None)

SECOND = 1_000_000_000


def _strict(text: str) -> object:
    def reject(token: str) -> object:
        raise ValueError(f"not JSON: {token}")

    return json.loads(text, parse_constant=reject)


# -- serialization ---------------------------------------------------------

# Anything an application might put in metadata, including what plain ``json`` rejects:
# non-finite floats, sets, and dictionaries keyed by a mix of types.
_scalars = st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=8)
_keys = st.text(max_size=4) | st.integers(-3, 3) | st.none() | st.booleans()
_anything = st.recursive(
    _scalars | st.frozensets(st.integers(-5, 5) | st.text(max_size=3), max_size=4),
    lambda children: (
        st.lists(children, max_size=4)
        | st.tuples(children, children)
        | st.dictionaries(_keys, children, max_size=4)
    ),
    max_leaves=20,
)


@settings
@given(_anything)
def test_serialization_is_always_strict_json_and_deterministic(value: object) -> None:
    text = jsonsafe.dumps(value)
    _strict(text)  # never a bare NaN/Infinity token, never an exception
    assert jsonsafe.dumps(copy.deepcopy(value)) == text


# What JSON represents exactly: used where a value must survive a round trip unchanged.
_json_scalars = (
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=8)
)
_json_values = st.recursive(
    _json_scalars,
    lambda children: (
        st.lists(children, max_size=4) | st.dictionaries(st.text(max_size=4), children, max_size=4)
    ),
    max_leaves=15,
)
_RESERVED = frozenset(obslog.api.logger._PROMOTABLE)
_metadata = st.dictionaries(
    st.text(min_size=1, max_size=6).filter(lambda key: key not in _RESERVED),
    _json_values.filter(lambda value: value is not None),  # a None field is omitted
    max_size=5,
)


@settings
@given(_metadata)
def test_json_formatter_round_trips_application_data(metadata: dict[str, object]) -> None:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m").info("evt", **metadata)
    [record] = sink.records

    line = obslog.formats.json().format(record)
    assert line == obslog.formats.json().format(record)  # deterministic (DIAG-004)
    parsed = _strict(line)
    assert parsed.get("metadata", {}) == metadata  # type: ignore[attr-defined]
    assert parsed["event"] == "evt"  # type: ignore[index]


# -- redaction never leaks -------------------------------------------------

SECRET = "s3cr3t-value-7f3a"  # contains "-", which the safe alphabet below cannot produce
_safe_text = st.text(alphabet=string.ascii_lowercase + string.digits, max_size=6)
_safe_keys = st.text(alphabet="abcdefgh", min_size=1, max_size=4)  # cannot spell a denylisted key
_denylisted = st.sampled_from(["password", "PASSWORD", "Password", "token", "ToKeN"])
_tree_with_secrets = st.recursive(
    _safe_text | st.integers() | st.builds(lambda key: {key: SECRET}, _denylisted),
    lambda children: (
        st.lists(children, max_size=3)
        | st.tuples(children, children)
        | st.dictionaries(_safe_keys, children, max_size=3)
    ),
    max_leaves=15,
)


@settings
@given(_tree_with_secrets, _tree_with_secrets)
def test_redaction_never_leaks_a_denylisted_key(payload: object, hint: object) -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[sink], processors=[Redact(["password", "token"])]
    )
    provider.get_logger("m").info("evt", payload=payload, hint={"h": hint}, password=SECRET)
    [record] = sink.records

    assert SECRET not in obslog.formats.json().format(record)
    assert record.metadata is not None and record.metadata["password"] == "***"


@settings
@given(_tree_with_secrets)
def test_redaction_leaves_everything_else_untouched(payload: object) -> None:
    def expected(value: object) -> object:
        if isinstance(value, dict):
            return {
                key: "***" if key.lower() in ("password", "token") else expected(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return type(value)(expected(item) for item in value)
        return value

    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m").info("evt", payload=payload)
    out = Redact(["password", "token"]).process(sink.records[0])
    assert out.metadata == {"payload": expected(payload)}


# -- flight recorder invariants --------------------------------------------

_steps = st.lists(
    st.tuples(
        st.integers(0, 4),  # which execution tree emits
        st.sampled_from(["debug", "debug", "info", "error"]),
        st.sampled_from([0, 0, 0, 1, 4]),  # seconds that pass first
        st.booleans(),  # emit from a nested operation scope?
    ),
    max_size=60,
)


@settings
@given(_steps, st.integers(1, 12), st.integers(1, 30), st.integers(1, 8))
def test_flight_recorder_invariants(
    steps: list[tuple[int, str, int, bool]], per_tree: int, total: int, budget: int
) -> None:
    live = MemorySink()
    deliveries: list[Incident] = []
    clock = FrozenClock()
    recorder = FlightRecorder(
        live,
        on_incident=deliveries.append,
        max_records=total,
        max_records_per_tree=per_tree,
        max_incident_records=budget,
        linger=2.0,
        dedup_interval=3.0,
        max_incidents_per_minute=5,
    )
    provider = obslog.Telemetry(
        level="TRACE", sinks=[recorder], clock=clock, id_generator=SequentialIds()
    )
    log = provider.get_logger("app")

    emitted = 0
    live_level = 0  # records at or above the live level
    for tree, level, wait, nested in steps:
        clock.advance(monotonic_ns=wait * SECOND)
        with obslog.context(execution_id=f"tree-{tree}"):
            if nested:
                with log.operation("scope"):
                    getattr(log, level)("step", n=emitted)
                emitted += 2  # the step and the scope's completion record (INFO)
                live_level += 1 + (level != "debug")
            else:
                getattr(log, level)("step", n=emitted)
                emitted += 1
                live_level += level != "debug"
        # Memory is bounded at every instant (DIAG-012).
        assert recorder.stats()["buffered"] <= total

    recorder.flush()  # settle whatever is still collecting
    stats = recorder.stats()
    shipped = live.records

    # Nothing is shipped twice, and the counters account for every shipped record.
    assert len({id(record) for record in shipped}) == len(shipped)
    assert stats["forwarded"] + stats["released"] == len(shipped)
    # Every record at or above the live level is shipped, whatever happened around it.
    assert sum(record.severity_number >= 9 for record in shipped) == live_level
    # Detail below the live level is shipped only for trees that triggered.
    triggered_trees = {
        record.root_execution or record.execution_id
        for record in shipped
        if record.severity_number >= 17
    }
    for record in shipped:
        if record.severity_number < 9:
            assert (record.root_execution or record.execution_id) in triggered_trees

    versions: dict[str, list[Incident]] = {}
    for delivery in deliveries:
        versions.setdefault(delivery.incident_id, []).append(delivery)
    assert stats["incidents"] == len(versions)
    assert stats["open"] == 0
    assert stats["incidents"] + stats["coalesced"] + stats["suppressed"] == stats["triggers"]

    for delivered in versions.values():
        # Delivered once (final) or twice (at the trigger, then final) - never more,
        # and always ending with the final form.
        assert [incident.final for incident in delivered] in ([True], [False, True])
        first, final = delivered[0], delivered[-1]
        assert first.trigger is first.records[-1]
        assert final.trigger is first.trigger
        assert final.records[: len(first.records)] == first.records  # it only ever adds
        assert final.truncated >= first.truncated

        for incident in delivered:
            records = incident.records
            assert 1 <= len(records) <= budget
            trigger = incident.trigger
            assert trigger is not None and trigger.severity_number >= 17
            # One execution tree, in emission order, with a self-consistent document.
            assert {record.root_execution or record.execution_id for record in records} == {
                incident.root
            }
            stamps = [record.timestamp_monotonic_ns for record in records]
            assert stamps == sorted(stamps)
            document = incident.to_dict()
            assert document["stats"]["record_count"] == len(records)
            assert document["trigger"] == incident.trigger_index
            outline = _walk(document["executions"])
            indices = sorted(index for node in outline for index in node["records"])
            assert indices == list(range(len(records)))  # every record in exactly one node


def _walk(nodes: list[dict[str, object]]) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    for node in nodes:
        found.append(node)
        found.extend(_walk(node["children"]))  # type: ignore[arg-type]
    return found


# -- stored records come back exactly --------------------------------------


@settings
@given(_metadata, st.lists(st.text(max_size=4), max_size=3), st.booleans())
def test_stored_records_round_trip(
    metadata: dict[str, object], tags: list[str], nested: bool
) -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("m")
    with obslog.context(execution_id="root", request_id="r"):
        if nested:
            with log.operation("scope"):
                log.warning("evt", tags=tags, **metadata)
        else:
            log.warning("evt", tags=tags, **metadata)

    for record in sink.records:
        line = obslog.formats.json().format(record)
        rebuilt = Record.from_dict(json.loads(line))
        assert rebuilt == record
        assert obslog.formats.json().format(rebuilt) == line  # and serializes the same


# -- secrets inside text ---------------------------------------------------

# A secret the way credentials look: one token, no whitespace or delimiters. (An
# unquoted value containing a space cannot be delimited by anyone; quote it or mask
# it by key.)
_TEXT_FIELDS = ("message", "error", "metadata", "tags", "hint")
_token = st.text(alphabet=string.ascii_letters + string.digits + "-_.~+/", min_size=6, max_size=24)
_filler = st.text(alphabet=string.ascii_lowercase + " ", max_size=12)
_embedding = st.sampled_from(
    [
        "{key}={secret}",
        "{key} = {secret}",
        "{key}: {secret}",
        '"{key}": "{secret}"',
        "'{key}': '{secret}'",
        "https://host/path?a=1&{key}={secret}&b=2",
        "({key}={secret})",
        "{key}={secret}, next=1",
    ]
)


@settings
@given(_token, _denylisted, _embedding, _filler, _filler)
def test_redaction_never_leaks_a_secret_embedded_in_text(
    secret: str, key: str, embedding: str, before: str, after: str
) -> None:
    hypothesis.assume(secret.lower() not in ("password", "token"))
    text = f"{before} {embedding.format(key=key, secret=secret)} {after}"
    hypothesis.assume(secret not in f"{before} {embedding.format(key=key, secret='')} {after}")

    sink = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[sink], processors=[Redact(["password", "token"])]
    )
    log = provider.get_logger("m")
    try:
        raise RuntimeError(text)
    except RuntimeError as exc:
        log.error("failed", error=exc, message=text, note=text, tags=[text], hint={"why": text})
    [record] = sink.records

    # Look where text is carried. Timestamps and generated ids are digits and hex, and a
    # secret made of those can match them by chance without anything having leaked.
    document = record.to_dict()
    carried = {name: document[name] for name in _TEXT_FIELDS if name in document}
    assert secret not in jsonsafe.dumps(carried)
