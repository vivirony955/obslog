"""M5 integration tests: stdlib bridge, ASGI middleware, OTel mapping."""

from __future__ import annotations

import asyncio
import importlib.util
import logging

import pytest

import obslog
from obslog.core.context import get_context
from obslog.integrations import ASGICorrelationMiddleware, LoggingSink, ObslogHandler
from obslog.integrations.opentelemetry import OTelExporter, record_to_otel
from obslog.integrations.stdlib import from_stdlib_level, to_stdlib_level
from obslog.testing import MemorySink


def _one_record(**fields: object) -> object:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("app").info("evt", **fields)
    return sink.records[0]


# -- stdlib bridge: obslog -> logging --------------------------------------


def test_logging_sink_forwards_to_stdlib(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("obslog.test.out")
    logger.setLevel(logging.DEBUG)
    provider = obslog.Telemetry(level="TRACE", sinks=[LoggingSink(logger)])
    with caplog.at_level(logging.DEBUG, logger="obslog.test.out"):
        provider.get_logger("app").warning("disk.full", free_mb=12)
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    assert caplog.records[0].obslog_record["event"] == "disk.full"


# -- stdlib bridge: logging -> obslog --------------------------------------


def test_obslog_handler_converts_stdlib_records() -> None:
    sink = MemorySink()
    obslog_logger = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("bridge")
    std = logging.getLogger("thirdparty.lib")
    std.setLevel(logging.DEBUG)
    std.addHandler(ObslogHandler(obslog_logger))
    try:
        std.error("kaboom %s", "now")
    finally:
        std.handlers.clear()

    assert len(sink.records) == 1
    r = sink.records[0]
    assert r.level == "ERROR"
    assert r.event == "thirdparty.lib"
    assert r.message == "kaboom now"
    assert r.component == "thirdparty.lib"


def test_obslog_handler_captures_exceptions() -> None:
    sink = MemorySink()
    obslog_logger = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("bridge")
    std = logging.getLogger("thirdparty.exc")
    std.addHandler(ObslogHandler(obslog_logger))
    try:
        try:
            raise ValueError("boom")
        except ValueError:
            std.exception("failed")
    finally:
        std.handlers.clear()

    r = sink.records[0]
    assert r.error is not None
    assert r.error["type"] == "ValueError"


def test_level_maps_round_trip() -> None:
    assert to_stdlib_level(9) == logging.INFO
    assert to_stdlib_level(21) == logging.CRITICAL
    assert to_stdlib_level(1) == 5
    assert from_stdlib_level(logging.WARNING).severity_text == "WARNING"
    assert from_stdlib_level(5).severity_text == "TRACE"


# -- ASGI middleware -------------------------------------------------------


def test_asgi_middleware_sets_correlation_context() -> None:
    seen: dict[str, object] = {}

    async def app(scope: dict, receive: object, send: object) -> None:
        seen.update(get_context())

    async def receive() -> dict:
        return {}

    async def send(message: dict) -> None:
        return None

    mw = ASGICorrelationMiddleware(app)
    scope = {"type": "http", "headers": [(b"x-request-id", b"req-7"), (b"x-trace-id", b"tr-9")]}
    asyncio.run(mw(scope, receive, send))

    assert seen["request_id"] == "req-7"
    assert seen["trace_id"] == "tr-9"
    assert "execution_id" in seen


def test_asgi_middleware_generates_request_id_when_absent() -> None:
    seen: dict[str, object] = {}

    async def app(scope: dict, receive: object, send: object) -> None:
        seen.update(get_context())

    async def receive() -> dict:
        return {}

    async def send(message: dict) -> None:
        return None

    mw = ASGICorrelationMiddleware(app, generate=lambda: "generated")
    asyncio.run(mw({"type": "http", "headers": []}, receive, send))
    assert seen["request_id"] == "generated"


def test_asgi_middleware_passes_through_non_http() -> None:
    called = {"n": 0}

    async def app(scope: dict, receive: object, send: object) -> None:
        called["n"] += 1

    async def receive() -> dict:
        return {}

    async def send(message: dict) -> None:
        return None

    mw = ASGICorrelationMiddleware(app)
    asyncio.run(mw({"type": "lifespan"}, receive, send))
    assert called["n"] == 1


# -- OpenTelemetry mapping -------------------------------------------------


def test_record_to_otel_mapping_is_lossless() -> None:
    record = _one_record(order_id=7, trace_id="tr-1")
    mapped = record_to_otel(record)
    # severity numbers are already OTel-aligned (API-011)
    assert mapped["severity_number"] == 9
    assert mapped["severity_text"] == "INFO"
    assert mapped["body"] == "evt"
    assert mapped["attributes"]["event.name"] == "evt"
    assert mapped["attributes"]["obslog.order_id"] == 7
    assert mapped["trace_id"] == "tr-1"
    assert isinstance(mapped["observed_time_unix_nano"], int)


def test_record_to_otel_carries_the_execution_tree_keys() -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("app")
    with obslog.context(execution_id="root"), log.operation("op"):
        log.info("inner")

    attributes = record_to_otel(sink.records[0])["attributes"]
    assert attributes["parent_execution"] == "root"
    assert attributes["root_execution"] == "root"


def test_otel_exporter_requires_extra_when_absent() -> None:
    if importlib.util.find_spec("opentelemetry") is not None:
        pytest.skip("opentelemetry is installed")
    with pytest.raises(ImportError, match="obslog-sdk\\[otel\\]"):
        OTelExporter()


def test_otel_exporter_emits_via_sdk() -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk._logs import LoggerProvider, LogRecordProcessor

    captured: list[object] = []

    class _Capture(LogRecordProcessor):
        def on_emit(self, log_data: object) -> None:
            captured.append(log_data)

        def emit(self, log_data: object) -> None:  # older API name
            captured.append(log_data)

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 0) -> bool:
            return True

    provider = LoggerProvider()
    provider.add_log_record_processor(_Capture())
    exporter = OTelExporter(provider.get_logger("obslog"))

    obslog.Telemetry(level="TRACE", sinks=[exporter]).get_logger("svc").error(
        "db.failed", error_code="DB_TIMEOUT", order_id=7, trace_id="tr1"
    )

    assert len(captured) == 1
    log_record = captured[0].log_record  # type: ignore[attr-defined]
    assert log_record.severity_text == "ERROR"
    assert log_record.attributes["event.name"] == "db.failed"
    assert log_record.attributes["obslog.order_id"] == 7
    exporter.shutdown()
