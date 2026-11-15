"""Trace context with OpenTelemetry and ASGI (PRODUCT.md EXT-008, EXT-009).

obslog does not create spans or propagate context between services. It has to read the
trace context that is already there and hand its records back correlated.
"""

from __future__ import annotations

import asyncio

import pytest

import obslog
from obslog.core.context import get_context
from obslog.diagnostics import FlightRecorder, Incident
from obslog.integrations import ASGICorrelationMiddleware
from obslog.integrations.opentelemetry import OTelExporter, OTelTraceContext, record_to_otel
from obslog.testing import MemorySink

TRACE = "0af7651916cd43dd8448eb211c80319c"
SPAN = "b7ad6b7169203331"


# -- OpenTelemetry ---------------------------------------------------------


def _otel_capture() -> tuple[OTelExporter, list[object]]:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk._logs import LoggerProvider, LogRecordProcessor

    captured: list[object] = []

    class Capture(LogRecordProcessor):
        def on_emit(self, log_data: object) -> None:
            captured.append(log_data.log_record)  # type: ignore[attr-defined]

        def emit(self, log_data: object) -> None:  # older API name
            captured.append(log_data.log_record)  # type: ignore[attr-defined]

        def shutdown(self) -> None:
            pass

        def force_flush(self, timeout_millis: int = 0) -> bool:
            return True

    provider = LoggerProvider()
    provider.add_log_record_processor(Capture())
    return OTelExporter(provider.get_logger("obslog")), captured


def _ids(log_record: object) -> tuple[str | None, str | None]:
    trace_id, span_id = log_record.trace_id, log_record.span_id  # type: ignore[attr-defined]
    return (
        format(trace_id, "032x") if trace_id else None,
        format(span_id, "016x") if span_id else None,
    )


def test_otel_exporter_carries_trace_and_span_ids() -> None:
    exporter, captured = _otel_capture()
    log = obslog.Telemetry(level="TRACE", sinks=[exporter]).get_logger("svc")

    log.error("db.failed", trace_id=TRACE, span_id=SPAN)
    log.info("trace.only", trace_id=TRACE)
    log.info("not.w3c", trace_id="tr-1", span_id="sp-1")
    log.info("no.ids")

    assert [_ids(record) for record in captured] == [
        (TRACE, SPAN),  # filed under its trace and span by any OTel backend
        (TRACE, None),
        (None, None),  # ids that are not W3C ids cannot be exported as such
        (None, None),
    ]
    assert captured[0].event_name == "db.failed"  # type: ignore[attr-defined]


def test_otel_exporter_falls_back_to_the_active_span() -> None:
    exporter, captured = _otel_capture()
    from opentelemetry.sdk.trace import TracerProvider

    log = obslog.Telemetry(level="TRACE", sinks=[exporter]).get_logger("svc")
    with TracerProvider().get_tracer("t").start_as_current_span("work") as span:
        log.info("inside")

    context = span.get_span_context()
    assert _ids(captured[0]) == (format(context.trace_id, "032x"), format(context.span_id, "016x"))


def test_otel_trace_context_stamps_records_from_the_active_span() -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider

    sink = MemorySink()
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], processors=[OTelTraceContext()])
    log = provider.get_logger("svc")

    log.info("outside")
    with TracerProvider().get_tracer("t").start_as_current_span("work") as span:
        log.info("inside")
        log.info("own.ids", trace_id="mine")

    context = span.get_span_context()
    outside, inside, own = sink.records
    assert (outside.trace_id, outside.span_id) == (None, None)  # no span, nothing invented
    assert inside.trace_id == format(context.trace_id, "032x")
    assert inside.span_id == format(context.span_id, "016x")
    # A record that names its own trace is left alone, rather than given a span id
    # that belongs to a different trace.
    assert (own.trace_id, own.span_id) == ("mine", None)


def test_incidents_carry_the_trace_of_the_active_span() -> None:
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider

    incidents: list[Incident] = []
    provider = obslog.Telemetry(
        level="TRACE",
        sinks=[FlightRecorder(on_incident=incidents.append, linger=0)],
        processors=[OTelTraceContext()],
    )
    log = provider.get_logger("svc")
    with TracerProvider().get_tracer("t").start_as_current_span("work") as span:
        log.debug("detail")
        log.error("failed")

    trace_id = format(span.get_span_context().trace_id, "032x")
    assert {record.trace_id for record in incidents[0].records} == {trace_id}


def test_record_to_otel_maps_the_event_name() -> None:
    sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("svc").info("order.completed")
    mapped = record_to_otel(sink.records[0])
    assert mapped["event_name"] == "order.completed"
    assert mapped["attributes"]["event.name"] == "order.completed"


# -- ASGI ------------------------------------------------------------------


async def _receive() -> dict[str, object]:
    return {}


async def _send(message: dict[str, object]) -> None:
    return None


def _context_seen(headers: list[tuple[bytes, bytes]], **options: object) -> dict[str, object]:
    seen: dict[str, object] = {}

    async def app(scope: dict[str, object], receive: object, send: object) -> None:
        seen.update(get_context())

    middleware = ASGICorrelationMiddleware(app, generate=lambda: "generated", **options)  # type: ignore[arg-type]
    asyncio.run(middleware({"type": "http", "headers": headers}, _receive, _send))
    return seen


def test_asgi_middleware_reads_w3c_traceparent() -> None:
    seen = _context_seen(
        [
            (b"traceparent", f"00-{TRACE}-{SPAN}-01".encode()),
            (b"x-trace-id", b"ignored-when-traceparent-is-valid"),
        ]
    )
    assert seen["trace_id"] == TRACE
    assert "span_id" not in seen  # the caller's span is not this service's span


@pytest.mark.parametrize(
    "traceparent",
    [b"garbage", f"00-{'0' * 32}-{SPAN}-01".encode(), f"00-{TRACE[:-1]}-{SPAN}-01".encode()],
)
def test_asgi_middleware_falls_back_when_traceparent_is_invalid(traceparent: bytes) -> None:
    with_fallback = _context_seen([(b"traceparent", traceparent), (b"x-trace-id", b"tr-9")])
    assert with_fallback["trace_id"] == "tr-9"
    assert "trace_id" not in _context_seen([(b"traceparent", traceparent)])


def test_asgi_middleware_sanitizes_inbound_ids() -> None:
    # A header is untrusted input that ends up on every record of the request.
    hostile = b"abc\r\n injected: 1" + b"x" * 500
    seen = _context_seen([(b"x-request-id", hostile), (b"x-trace-id", b" \t ")])

    request_id = str(seen["request_id"])
    assert request_id.startswith("abcinjected:1")
    assert len(request_id) == 128
    assert not any(character.isspace() for character in request_id)
    assert "trace_id" not in seen  # nothing usable was left
    assert _context_seen([(b"x-request-id", b"\r\n")])["request_id"] == "generated"


def test_asgi_access_log_scopes_the_request_as_an_operation() -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("web")

    async def app(scope: dict[str, object], receive: object, send: object) -> None:
        log.info("handler.ran")
        await send({"type": "http.response.start", "status": 201})  # type: ignore[operator]
        await send({"type": "http.response.body"})  # type: ignore[operator]

    middleware = ASGICorrelationMiddleware(app, access_log=True, logger=log)
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/orders",
        "headers": [(b"x-request-id", b"r-1")],
    }
    asyncio.run(middleware(scope, _receive, _send))

    handler, access = sink.records
    assert access.event == "http.request"
    assert access.metadata == {"method": "POST", "path": "/orders", "status": 201}
    assert access.duration_ns is not None
    assert (access.request_id, handler.request_id) == ("r-1", "r-1")
    # The request is the root of its execution tree, with an explicit end.
    assert handler.execution_id == access.execution_id
    assert (access.parent_execution, access.root_execution) == (None, None)


def test_asgi_access_log_lets_an_incident_settle_when_the_request_ends() -> None:
    deliveries: list[Incident] = []
    provider = obslog.Telemetry(
        level="TRACE", sinks=[FlightRecorder(on_incident=deliveries.append)]
    )
    log = provider.get_logger("web")

    async def app(scope: dict[str, object], receive: object, send: object) -> None:
        log.debug("detail")
        with log.operation("charge"):
            raise RuntimeError("handler exploded")

    middleware = ASGICorrelationMiddleware(app, access_log=True, logger=log)
    with pytest.raises(RuntimeError):
        asyncio.run(middleware({"type": "http", "method": "GET", "path": "/"}, _receive, _send))

    # Delivered at the trigger, then final as soon as the request's own scope closed:
    # no waiting for the linger window, no flush.
    assert [delivery.final for delivery in deliveries] == [False, True]
    assert [record.event for record in deliveries[1].records] == [
        "detail",
        "charge",
        "http.request",
    ]
    assert deliveries[1].records[-1].level == "ERROR"
