"""OpenTelemetry exporter (PRODUCT.md §14, EXT-005, NFR-COMPAT-003).

obslog severity numbers are already OpenTelemetry-aligned (API-011), so mapping a
Record to an OTel log record is direct and lossless. :func:`record_to_otel` performs
that pure mapping (no OTel dependency required); :class:`OTelExporter` is a sink that
forwards records to an OpenTelemetry ``Logger`` (requires the ``otel`` extra).
"""

from __future__ import annotations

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
    "error_code",
    "duration_ns",
)


def _timestamp_unix_nano(timestamp: str) -> int | None:
    try:
        return int(datetime.fromisoformat(timestamp).timestamp() * 1_000_000_000)
    except ValueError:  # pragma: no cover - defensive
        return None


def record_to_otel(record: Record) -> dict[str, Any]:
    """Map an obslog Record to an OpenTelemetry-shaped log record dict (lossless)."""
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
    from the global OTel logger provider. Requires ``pip install obslog[otel]``.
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


def _require_otel() -> Any:
    try:
        import opentelemetry._logs as otel_logs
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise ImportError(
            "OTelExporter requires OpenTelemetry; install with: pip install obslog[otel]"
        ) from exc
    return otel_logs


def _default_otel_logger() -> Any:
    otel_logs = _require_otel()
    return otel_logs.get_logger("obslog")


def _build_otel_log_record(mapped: dict[str, Any]) -> Any:
    otel_logs = _require_otel()
    return otel_logs.LogRecord(
        timestamp=mapped["observed_time_unix_nano"],
        severity_number=otel_logs.SeverityNumber(mapped["severity_number"]),
        severity_text=mapped["severity_text"],
        body=mapped["body"],
        attributes=mapped["attributes"],
    )
