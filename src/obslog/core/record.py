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
#: 1.1 added the optional ``root_execution`` field (additive; SCHEMA-009, ADR-0002).
SCHEMA_VERSION = "1.1"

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
    "root_execution",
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

_REQUIRED = frozenset(
    {"schema_version", "timestamp", "event", "level", "severity_number", "severity_text"}
)
#: Reserved fields and the JSON type each holds (``tags`` is handled separately).
_FIELD_TYPES: dict[str, type] = {
    "schema_version": str,
    "timestamp": str,
    "timestamp_monotonic_ns": int,
    "event": str,
    "message": str,
    "level": str,
    "severity_number": int,
    "severity_text": str,
    "component": str,
    "module": str,
    "function": str,
    "caller": Mapping,
    "execution_id": str,
    "request_id": str,
    "trace_id": str,
    "span_id": str,
    "parent_execution": str,
    "root_execution": str,
    "operation": str,
    "phase": str,
    "duration_ns": int,
    "error": Mapping,
    "error_code": str,
    "metadata": Mapping,
    "hint": Mapping,
    "resource": Mapping,
}
_TYPE_NAMES = {str: "a string", int: "an integer", Mapping: "an object"}

_new = object.__new__
_set = object.__setattr__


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
    # Added in schema 1.1. Declared last so the positional order of the 1.0 fields is
    # unchanged; its place in serialized output is set by ``_CANONICAL_ORDER``.
    root_execution: str | None = None

    @classmethod
    def _of(cls, fields: dict[str, object]) -> Record:
        """Build a record from the fields that are set (the hot path; NFR-PERF-003).

        Equivalent to ``Record(**fields)`` at about a ninth of the cost. The
        ``__init__`` a frozen dataclass generates assigns each of its fields through
        ``object.__setattr__``; this installs the instance dictionary in one step
        instead, and every field left out resolves to its class-level default
        (``None``). ``fields`` must hold the six required fields, and belongs to the
        record afterwards.
        """
        record = _new(cls)
        _set(record, "__dict__", fields)
        return record

    def _evolve(self, **changes: object) -> Record:
        """Return a copy with ``changes`` applied (``dataclasses.replace``, but cheap).

        Processors that rewrite a record (redaction, enrichment) run on every record, so
        this avoids the generated ``__init__`` for the same reason as :meth:`_of`.
        """
        return Record._of({**self.__dict__, **changes})

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> Record:
        """Rebuild a record from its serialized form (the inverse of :meth:`to_dict`).

        Accepts any 1.x record: reserved fields this version does not know are ignored,
        as ``SCHEMA-006`` requires of a consumer. Raises ``ValueError`` naming the field
        when a required field is missing or a field has the wrong type, so a stored log
        can be checked line by line.
        """
        if not isinstance(data, Mapping):
            raise ValueError(f"a record must be a JSON object, got {type(data).__name__}")
        fields: dict[str, object] = {}
        for name, expected in _FIELD_TYPES.items():
            value = data.get(name)
            if value is None:
                if name in _REQUIRED:
                    raise ValueError(f"missing required field {name!r}")
                continue
            if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
                raise ValueError(
                    f"field {name!r} must be {_TYPE_NAMES[expected]}, got {type(value).__name__}"
                )
            fields[name] = value
        tags = data.get("tags")
        if tags is not None:
            if not isinstance(tags, (list, tuple)) or not all(isinstance(t, str) for t in tags):
                raise ValueError("field 'tags' must be an array of strings")
            fields["tags"] = tuple(tags)
        return cls._of(fields)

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
