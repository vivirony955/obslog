"""The Record — obslog's immutable unit of evidence (PRODUCT.md §8, SCHEMA-*).

This dataclass is the central data contract. Its reserved fields and types mirror
``schemas/obslog.record.schema.json`` and are frozen in 1.0 (SCHEMA-001). Application
data lives under ``metadata`` / ``tags`` (SCHEMA-002); the SDK never interprets it.

``slots`` are intentionally not enabled yet (dataclass ``slots=True`` requires Python
3.10+, and obslog supports 3.9); this is revisited as a performance task in M4.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

#: Current Record schema version (independent of the package version; SCHEMA-007).
SCHEMA_VERSION = "1.0"

#: Deterministic, canonical field order for serialization (SCHEMA-005, DIAG-004).
_CANONICAL_ORDER = (
    "schema_version",
    "timestamp",
    "timestamp_monotonic_ns",
    "event",
    "message",
    "level",
    "severity_number",
    "severity_text",
    "component",
    "module",
    "function",
    "caller",
    "execution_id",
    "request_id",
    "trace_id",
    "span_id",
    "parent_execution",
    "operation",
    "phase",
    "duration_ns",
    "error",
    "error_code",
    "tags",
    "metadata",
    "hint",
    "resource",
)


@dataclass(frozen=True)
class Record:
    """An immutable, schema-versioned unit of evidence (SCHEMA-004)."""

    # Required reserved fields.
    schema_version: str
    timestamp: str
    event: str
    level: str
    severity_number: int
    severity_text: str

    # Optional reserved fields.
    timestamp_monotonic_ns: int | None = None
    message: str | None = None
    component: str | None = None
    module: str | None = None
    function: str | None = None
    caller: Mapping[str, object] | None = None
    execution_id: str | None = None
    request_id: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    parent_execution: str | None = None
    operation: str | None = None
    phase: str | None = None
    duration_ns: int | None = None
    error: Mapping[str, object] | None = None
    error_code: str | None = None
    tags: tuple[str, ...] | None = None
    metadata: Mapping[str, object] | None = None
    hint: Mapping[str, object] | None = None
    resource: Mapping[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        """Return reserved fields in canonical order, omitting unset (``None``) ones.

        ``tags`` is emitted as a list for JSON friendliness; empty ``metadata`` is
        omitted. The canonical ordering makes output deterministic (SCHEMA-005).
        """
        out: dict[str, object] = {}
        for name in _CANONICAL_ORDER:
            value = getattr(self, name)
            if value is None:
                continue
            if name == "metadata" and not value:
                continue
            if name == "tags":
                out[name] = list(value)
                continue
            out[name] = value
        return out
