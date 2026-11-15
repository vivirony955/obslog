"""Component-level tests: levels, formatters, sinks, provider config, helpers.

Complements ``test_logging.py`` (the end-to-end behavior) with focused coverage of
the building blocks (PRODUCT.md FR-023).
"""

from __future__ import annotations

import io
import json

import pytest

import obslog
from obslog.api.levels import Level
from obslog.formatters import ConsoleFormatter, JsonFormatter
from obslog.testing import FrozenClock, MemorySink, SequentialIds


def _record(**call: object) -> object:
    sink = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[sink], clock=FrozenClock(), id_generator=SequentialIds()
    )
    provider.get_logger("mod").info("evt", **call)
    return sink.records[0]


# -- levels ----------------------------------------------------------------


def test_level_parse_accepts_name_level_and_number() -> None:
    assert Level.parse("info") is Level.INFO
    assert Level.parse(Level.ERROR) is Level.ERROR
    assert Level.parse(9) is Level.INFO


def test_level_parse_rejects_bad_inputs() -> None:
    with pytest.raises(ValueError, match="unknown level"):
        Level.parse("nope")
    with pytest.raises(ValueError, match="no level with severity number"):
        Level.parse(999)
    with pytest.raises(TypeError):
        Level.parse(1.5)  # type: ignore[arg-type]


# -- logger surface --------------------------------------------------------


def test_all_level_methods_and_generic_log() -> None:
    with obslog.testing.capture() as records:
        log = obslog.get_logger("t")
        log.trace("trace.evt")
        log.debug("debug.evt")
        log.log("INFO", "info.evt")
        log.warning("warn.evt")
        log.critical("crit.evt", error=ValueError("x"), error_code="C1")
    levels = [r.level for r in records]
    assert levels == ["TRACE", "DEBUG", "INFO", "WARNING", "CRITICAL"]
    assert records[-1].error_code == "C1"
    assert records[-1].error is not None


def test_try_unbind_removes_field() -> None:
    with obslog.testing.capture() as records:
        log = obslog.get_logger("t").bind(a=1, b=2).try_unbind("a")
        log.info("e")
    assert records[0].metadata == {"b": 2}


def test_error_accepts_mapping_and_tags_and_hint() -> None:
    r = _record(
        error={"type": "Custom", "message": "m"},
        error_code="E9",
        tags="single",
        hint={"category": "timeout"},
    )
    assert r.error == {"type": "Custom", "message": "m", "code": "E9"}  # type: ignore[attr-defined]
    assert r.tags == ("single",)  # type: ignore[attr-defined]
    assert r.hint == {"category": "timeout"}  # type: ignore[attr-defined]


def test_tags_sequence_is_coerced_to_string_tuple() -> None:
    r = _record(tags=["a", 2])
    assert r.tags == ("a", "2")  # type: ignore[attr-defined]


def test_tags_are_deterministic_and_unique() -> None:
    # A set has no order of its own, so it is sorted (SCHEMA-005); repeats are dropped
    # because the published schema requires unique tags.
    labels = {"h", "c", "f", "a", "g", "b", "e", "d"}  # enough that luck cannot order it
    assert _record(tags=labels).tags == tuple("abcdefgh")  # type: ignore[attr-defined]
    assert _record(tags=frozenset({2, 1})).tags == ("1", "2")  # type: ignore[attr-defined]
    assert _record(tags=["x", "y", "x"]).tags == ("x", "y")  # type: ignore[attr-defined]


# -- formatters ------------------------------------------------------------


def test_console_formatter_renders_header_fields_and_message() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    log = provider.get_logger("m")
    try:
        raise KeyError("k")
    except KeyError as exc:
        log.error("op.fail", error=exc, message="human msg", tags=["x"], detail=1)

    out = ConsoleFormatter().format(sink.records[0])
    assert "ERROR" in out
    assert "op.fail" in out
    assert "detail=1" in out
    assert "- human msg" in out


def test_console_factory_returns_formatter() -> None:
    assert isinstance(obslog.formats.console(), ConsoleFormatter)


def test_json_formatter_falls_back_to_repr_for_unserializable() -> None:
    class Widget:
        pass

    out = JsonFormatter().format(_record(obj=Widget()))  # type: ignore[arg-type]
    parsed = json.loads(out)
    assert "Widget object" in parsed["metadata"]["obj"]


# -- sinks -----------------------------------------------------------------


def test_stream_sink_autodetects_json_for_non_tty() -> None:
    buf = io.StringIO()
    sink = obslog.sinks.Stream(stream=buf)  # no formatter -> JSON (not a TTY)
    provider = obslog.Telemetry(level="TRACE", sinks=[sink])
    provider.get_logger("t").info("e", a=1)
    sink.flush()
    assert '"event":"e"' in buf.getvalue()


def test_stream_sink_autodetects_console_for_tty() -> None:
    class _TTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    buf = _TTY()
    sink = obslog.sinks.Stream(stream=buf)  # no formatter -> console (TTY)
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("t").info("e")
    assert "INFO" in buf.getvalue()
    assert "{" not in buf.getvalue()  # console, not JSON


def test_multi_sink_fans_out() -> None:
    a, b = MemorySink(), MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[obslog.sinks.Multi(a, b)])
    provider.get_logger("t").info("e")
    assert len(a.records) == 1
    assert len(b.records) == 1


def test_null_sink_discards() -> None:
    provider = obslog.Telemetry(level="TRACE", sinks=[obslog.sinks.Null()])
    provider.get_logger("t").info("e")  # must not raise


def test_memory_sink_clear() -> None:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("t").info("e")
    assert len(sink.records) == 1
    sink.clear()
    assert sink.records == []


def test_sink_failure_is_isolated(capsys: pytest.CaptureFixture[str]) -> None:
    class Boom:
        def emit(self, record: object) -> None:
            raise RuntimeError("boom")

    good = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[Boom(), good])
    provider.get_logger("t").info("e")  # must not raise (NFR-MAINT-004)
    assert len(good.records) == 1  # the healthy sink still received the record
    assert "Boom failed" in capsys.readouterr().err


# -- provider / configuration ----------------------------------------------


def test_configure_in_place_is_observed_by_loggers() -> None:
    sink = MemorySink()
    obslog.configure(level="DEBUG", sinks=[sink])
    obslog.get_logger("x").debug("e")
    assert len(sink.records) == 1


def test_top_level_new_id_is_unique_string() -> None:
    assert obslog.new_id() != obslog.new_id()
    assert isinstance(obslog.new_id(), str)


# -- test doubles ----------------------------------------------------------


def test_frozen_clock_advance() -> None:
    clock = FrozenClock()
    clock.advance(seconds=1, monotonic_ns=5)
    assert clock.monotonic_ns() == 5
    assert clock.now().isoformat() == "2026-01-01T00:00:01+00:00"
