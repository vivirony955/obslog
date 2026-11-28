"""OpenTelemetry integration (PRODUCT.md §14, EXT-005, EXT-008, NFR-COMPAT-003).

obslog severity numbers are already OpenTelemetry-aligned (API-011), so mapping a
Record to an OTel log record is direct. Three pieces, all behind the ``otel`` extra:

- :func:`record_to_otel` — the pure mapping (no OTel dependency required).
- :class:`OTelExporter` — a sink that forwards records to an OpenTelemetry ``Logger``,
  carrying each record's trace and span ids so a backend files the log under its trace.
- :class:`OTelTraceContext` — a processor that stamps records with the ids of the
  *active* OpenTelemetry span, so an application already traced with OpenTelemetry gets
  correlated obslog records (and incidents) without passing ids by hand.

obslog does not create spans or propagate context between services: that is
OpenTelemetry's job. It reads the trace context OpenTelemetry established and hands its
records back in OpenTelemetry's shape.
"""

from __future__ import annotations

import inspect
from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from obslog.core.record import Record

# Reserved fields promoted to OTel attributes (when present).
_ATTRIBUTE_FIELDS = (
    "module",
    "component",
    "operation",
    "phase",
    "execution_id",
    "request_id",
    "parent_execution",
    "root_execution",
    "error_code",
    "duration_ns",
)


def _timestamp_unix_nano(timestamp: str) -> int | None:
    try:
        return int(datetime.fromisoformat(timestamp).timestamp() * 1_000_000_000)
    except ValueError:  # pragma: no cover - defensive
        return None


def _hex_id(value: str | None, digits: int) -> int | None:
    """Return ``value`` as an OTel id (non-zero, exactly ``digits`` hex chars) or ``None``."""
    if value is None or len(value) != digits:
        return None
    try:
        number = int(value, 16)
    except ValueError:
        return None
    return number or None


def record_to_otel(record: Record) -> dict[str, Any]:
    """Map an obslog Record to an OpenTelemetry-shaped log record dict."""
    attributes: dict[str, object] = {"event.name": record.event}
    for name in _ATTRIBUTE_FIELDS:
        value = getattr(record, name)
        if value is not None:
            attributes[name] = value
    if record.metadata:
        for key, value in record.metadata.items():
            attributes[f"obslog.{key}"] = value
    if record.tags:
        attributes["obslog.tags"] = list(record.tags)

    return {
        "body": record.message if record.message is not None else record.event,
        "event_name": record.event,
        "severity_number": record.severity_number,
        "severity_text": record.severity_text,
        "timestamp": record.timestamp,
        "observed_time_unix_nano": _timestamp_unix_nano(record.timestamp),
        "trace_id": record.trace_id,
        "span_id": record.span_id,
        "attributes": attributes,
        "resource": dict(record.resource) if record.resource else {},
    }


class OTelExporter:
    """A sink that forwards records to an OpenTelemetry ``Logger``.

    Pass an OTel logger (anything with ``emit(LogRecord)``), or leave it to be resolved
    from the global OTel logger provider. Requires ``pip install obslog-sdk[otel]``.

    A record whose ``trace_id`` is a W3C trace id (32 hex digits) is exported under that
    trace — with its ``span_id`` when that is 16 hex digits. A record with no usable
    trace id is left to the OTel SDK, which attaches the span active on the calling
    thread, if any. The resource is the OTel ``LoggerProvider``'s; obslog's own resource
    is not exported.
    """

    def __init__(self, otel_logger: Any | None = None) -> None:
        if otel_logger is None:
            otel_logger = _default_otel_logger()
        self._logger = otel_logger

    def emit(self, record: Record) -> None:
        log_record = _build_otel_log_record(record_to_otel(record))
        self._logger.emit(log_record)

    def shutdown(self) -> None:
        shutdown = getattr(self._logger, "shutdown", None)
        if callable(shutdown):
            shutdown()


class OTelTraceContext:
    """A processor that stamps records with the active OpenTelemetry span's ids.

    Put it in the processor list of an application traced with OpenTelemetry::

        obslog.configure(processors=[OTelTraceContext(), Redact([...])], sinks=[...])

    A record that already carries a ``trace_id`` is left exactly as it is: its ids were
    chosen by the application, and a span id from a different trace would be wrong.
    Processors run on the thread that logs, which is where the active span is known —
    so this must come before any ``Batching`` sink, not after it.
    """

    def __init__(self) -> None:
        self._trace = _require_otel_trace()

    def process(self, record: Record) -> Record:
        if record.trace_id is not None:
            return record
        span_context = self._trace.get_current_span().get_span_context()
        if not span_context.is_valid:
            return record
        changes: dict[str, object] = {"trace_id": format(span_context.trace_id, "032x")}
        if record.span_id is None:
            changes["span_id"] = format(span_context.span_id, "016x")
        return record._evolve(**changes)


def _require_otel() -> Any:
    try:
        import opentelemetry._logs as otel_logs
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ImportError(
            "OTelExporter requires OpenTelemetry; install with: pip install obslog-sdk[otel]"
        ) from exc
    return otel_logs


def _require_otel_trace() -> Any:
    try:
        from opentelemetry import trace
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ImportError(
            "OTelTraceContext requires OpenTelemetry; install with: pip install obslog-sdk[otel]"
        ) from exc
    return trace


def _default_otel_logger() -> Any:
    otel_logs = _require_otel()
    return otel_logs.get_logger("obslog")


_log_record_parameters: frozenset[str] | None = None


def _build_otel_log_record(mapped: dict[str, Any]) -> Any:
    global _log_record_parameters
    otel_logs = _require_otel()
    accepted = _log_record_parameters
    if accepted is None:
        # The LogRecord constructor has changed across OTel releases (the logs signal
        # is not yet stable), so pass only what the installed version accepts.
        accepted = frozenset(inspect.signature(otel_logs.LogRecord.__init__).parameters)
        _log_record_parameters = accepted

    arguments: dict[str, Any] = {
        "timestamp": mapped["observed_time_unix_nano"],
        "severity_number": otel_logs.SeverityNumber(mapped["severity_number"]),
        "severity_text": mapped["severity_text"],
        "body": mapped["body"],
        "attributes": mapped["attributes"],
    }
    if "event_name" in accepted:
        arguments["event_name"] = mapped["event_name"]

    trace_id = _hex_id(mapped["trace_id"], 32)
    if trace_id is not None:
        span_id = _hex_id(mapped["span_id"], 16) or 0
        trace = _require_otel_trace()
        if "context" in accepted:
            span_context = trace.SpanContext(
                trace_id=trace_id,
                span_id=span_id,
                is_remote=True,
                trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED),
            )
            arguments["context"] = trace.set_span_in_context(trace.NonRecordingSpan(span_context))
        elif "trace_id" in accepted:  # pragma: no cover - OTel releases before `context`
            arguments.update(
                trace_id=trace_id,
                span_id=span_id,
                trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED),
            )
    return otel_logs.LogRecord(**arguments)
