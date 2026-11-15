"""The core emit path (PRODUCT.md FR-001, API-019, NFR-PERF-003/004, SCHEMA-001).

Record construction and reconstruction, what a log call does with awkward input
(failing lazy fields, error values of any shape), opt-in caller capture, and the clock.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import logging
import pickle
from datetime import datetime
from pathlib import Path

import pytest

import obslog
from obslog.core.clock import SystemClock
from obslog.core.record import Record
from obslog.integrations import ObslogHandler
from obslog.testing import MemorySink

REQUIRED = {
    "schema_version": "1.1",
    "timestamp": "2026-01-01T00:00:00+00:00",
    "event": "e",
    "level": "INFO",
    "severity_number": 9,
    "severity_text": "INFO",
}


def _log(**options: object) -> tuple[obslog.Logger, MemorySink]:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], **options)  # type: ignore[arg-type]
    return provider.get_logger("t"), sink


# -- building records ------------------------------------------------------


def test_fast_constructor_is_equivalent_to_the_generated_one() -> None:
    fields = {**REQUIRED, "execution_id": "x", "metadata": {"a": 1}, "tags": ("t",)}
    fast = Record._of(dict(fields))
    slow = Record(**fields)  # type: ignore[arg-type]

    assert fast == slow
    assert fast.to_dict() == slow.to_dict()
    assert repr(fast) == repr(slow)
    assert dataclasses.asdict(fast) == dataclasses.asdict(slow)
    assert (fast.message, fast.root_execution) == (None, None)  # unset: the class default
    assert dataclasses.replace(fast, event="other").event == "other"
    with pytest.raises(dataclasses.FrozenInstanceError):
        fast.event = "changed"  # type: ignore[misc]


def test_evolve_copies_and_leaves_the_original_untouched() -> None:
    record = Record._of({**REQUIRED, "metadata": {"a": 1}})
    changed = record._evolve(metadata={"a": 2}, message="m")

    assert (record.metadata, record.message) == ({"a": 1}, None)
    assert (changed.metadata, changed.message, changed.event) == ({"a": 2}, "m", "e")


def test_emitted_records_survive_pickling() -> None:
    log, sink = _log()
    with obslog.context(execution_id="root"), log.operation("op"):
        log.info("inside", n=1, tags=["a"])
    for record in sink.records:
        assert pickle.loads(pickle.dumps(record)) == record


# -- rebuilding records ----------------------------------------------------


def test_from_dict_round_trips_what_the_formatter_writes() -> None:
    log, sink = _log()
    with obslog.context(execution_id="root", request_id="r-1"), log.operation("op"):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            log.error("failed", error=exc, error_code="E1", tags=["a", "b"], hint={"k": 1}, n=1)

    assert len(sink.records) == 2
    for record in sink.records:
        stored = json.loads(obslog.formats.json().format(record))
        rebuilt = Record.from_dict(stored)
        assert rebuilt == record
        assert rebuilt.to_dict() == record.to_dict()


def test_from_dict_ignores_fields_it_does_not_know() -> None:
    # A consumer must accept a newer 1.x record (SCHEMA-006).
    record = Record.from_dict({**REQUIRED, "added_in_a_later_schema": {"x": 1}})
    assert record.event == "e"
    assert "added_in_a_later_schema" not in record.to_dict()


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({}, "missing required field 'schema_version'"),
        ({**REQUIRED, "event": None}, "missing required field 'event'"),
        ({**REQUIRED, "severity_number": "9"}, "'severity_number' must be an integer, got str"),
        ({**REQUIRED, "severity_number": True}, "'severity_number' must be an integer, got bool"),
        ({**REQUIRED, "event": 7}, "'event' must be a string, got int"),
        ({**REQUIRED, "metadata": [1]}, "'metadata' must be an object, got list"),
        ({**REQUIRED, "tags": "a"}, "'tags' must be an array of strings"),
        ({**REQUIRED, "tags": [1]}, "'tags' must be an array of strings"),
        ([1], "a record must be a JSON object, got list"),
    ],
)
def test_from_dict_names_what_is_wrong(data: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Record.from_dict(data)  # type: ignore[arg-type]


# -- awkward input ---------------------------------------------------------


def test_a_failing_lazy_field_becomes_evidence_not_an_exception() -> None:
    log, sink = _log()
    log.info("e", ok=obslog.lazy(lambda: 1), bad=obslog.lazy(lambda: 1 / 0))  # must not raise

    assert sink.records[0].metadata == {
        "ok": 1,
        "bad": "<lazy field failed: ZeroDivisionError: division by zero>",
    }


def test_error_mapping_keeps_schema_keys_and_moves_the_rest_to_metadata() -> None:
    log, sink = _log()
    log.error(
        "api.failed",
        error={"type": "RateLimited", "message": "slow down", "code": 429, "retry_after": 5},
        attempt=2,
    )

    [record] = sink.records
    # The published schema allows only these keys inside `error` ...
    assert record.error == {"type": "RateLimited", "message": "slow down", "code": "429"}
    # ... so anything else is kept, but where application data belongs.
    assert record.metadata == {"attempt": 2, "error.retry_after": 5}


def test_error_mapping_without_type_or_message_still_conforms() -> None:
    log, sink = _log()
    log.error("failed", error={"detail": "no type given", "stack": None})

    [record] = sink.records
    assert record.error == {"type": "Error", "message": ""}
    assert record.metadata == {"error.detail": "no type given"}


def test_a_plain_value_as_error_becomes_the_message() -> None:
    log, sink = _log()
    log.error("failed", error="disk is full")

    assert sink.records[0].error == {"type": "Error", "message": "disk is full"}


def test_error_code_is_mirrored_whichever_layer_supplies_it() -> None:
    log, sink = _log()
    # The error is bound first and the code arrives later, in the call.
    log.bind(error=ValueError("boom")).error("failed", error_code="LATE")

    [record] = sink.records
    assert record.error_code == "LATE"
    assert record.error is not None and record.error["code"] == "LATE"
    assert record.error["type"] == "ValueError"


def test_non_string_values_for_string_fields_are_stringified() -> None:
    log, sink = _log()
    log.info(404, request_id=7, component=None)  # type: ignore[arg-type]

    [record] = sink.records
    assert (record.event, record.request_id, record.component) == ("404", "7", None)


# -- caller capture (opt-in) -----------------------------------------------


def test_caller_capture_is_off_by_default() -> None:
    log, sink = _log()
    log.info("e")
    assert (sink.records[0].function, sink.records[0].caller) == (None, None)


def test_caller_capture_records_the_log_call_site() -> None:
    log, sink = _log(capture_caller=True)
    frame = inspect.currentframe()
    assert frame is not None
    expected_line = frame.f_lineno + 1
    log.info("here")

    [record] = sink.records
    assert record.function is not None
    assert record.function.endswith("test_caller_capture_records_the_log_call_site")
    assert record.caller is not None
    assert Path(str(record.caller["file"])).name == Path(__file__).name
    assert record.caller["line"] == expected_line
    assert record.caller["function"] == record.function


def test_caller_capture_points_at_user_code_for_operations_and_the_stdlib_bridge() -> None:
    log, sink = _log(capture_caller=True)
    with log.operation("op"):  # emitted from inside contextlib and the SDK
        pass
    standard = logging.getLogger("thirdparty.caller")
    standard.addHandler(ObslogHandler(log))
    try:
        standard.warning("from the standard library")  # emitted from inside `logging`
    finally:
        standard.handlers.clear()

    assert len(sink.records) == 2
    for record in sink.records:
        assert record.caller is not None
        assert Path(str(record.caller["file"])).name == Path(__file__).name


def test_caller_capture_output_conforms_and_serializes() -> None:
    log, sink = _log(capture_caller=True)
    log.info("e")
    stored = json.loads(obslog.formats.json().format(sink.records[0]))
    assert set(stored["caller"]) == {"file", "line", "function"}
    assert isinstance(stored["caller"]["line"], int)


# -- clock -----------------------------------------------------------------


def test_system_clock_timestamp_agrees_with_now_and_has_a_fixed_width() -> None:
    clock = SystemClock()
    before = clock.now()
    stamp = clock.timestamp()
    after = clock.now()

    assert before <= datetime.fromisoformat(stamp) <= after
    # Always microseconds and an offset: equal width, so timestamps sort as text.
    assert len(stamp) == 32
    assert (stamp[10], stamp[19], stamp[26:]) == ("T", ".", "+00:00")
    assert clock.timestamp() >= stamp


def test_system_clock_timestamp_follows_the_clock_across_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The date and time to the second are cached; the cache must not outlive its second.
    moments = iter(
        [
            1_800_000_000_000_001_000,  # 2027-01-15T08:00:00.000001
            1_800_000_000_999_999_000,  # the same second, its last microsecond
            1_800_000_001_000_000_000,  # the next second
            1_800_003_600_500_000_000,  # an hour later
        ]
    )
    monkeypatch.setattr("obslog.core.clock.time.time_ns", lambda: next(moments))
    clock = SystemClock()

    assert [clock.timestamp() for _ in range(4)] == [
        "2027-01-15T08:00:00.000001+00:00",
        "2027-01-15T08:00:00.999999+00:00",
        "2027-01-15T08:00:01.000000+00:00",
        "2027-01-15T09:00:00.500000+00:00",
    ]


def test_default_provider_timestamps_parse_and_custom_clocks_still_work() -> None:
    log, sink = _log()
    log.info("e")
    assert datetime.fromisoformat(sink.records[0].timestamp).tzinfo is not None

    class WholeSecondClock:  # a clock with no fast path: only the protocol
        def now(self) -> datetime:
            return datetime.fromisoformat("2030-05-06T07:08:09+00:00")

        def monotonic_ns(self) -> int:
            return 42

    log, sink = _log(clock=WholeSecondClock())
    log.info("e")
    assert sink.records[0].timestamp == "2030-05-06T07:08:09+00:00"
    assert sink.records[0].timestamp_monotonic_ns == 42
