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

#: What a retained record costs before anything it carries is counted: the instance,
#: its field dictionary, and the short strings every record has (ADR-0005).
_RECORD_BYTES = 640
#: Allowance for one entry of a mapping (its key and slot) or one item of a sequence.
_ENTRY_BYTES = 60
_ITEM_BYTES = 8
_SCALAR_BYTES = 32
_TEXT_BYTES = 50
#: Most values looked at while weighing one record; the rest are counted, not visited.
_MAX_WEIGHED = 2048
_SCALARS = frozenset({int, float, bool, type(None)})
_SEQUENCES = frozenset({list, tuple, set, frozenset})


def _weigh(value: object) -> int:
    """Approximate the bytes ``value`` holds, visiting a bounded number of values.

    Iterative and budgeted, so a deep, huge or self-referencing structure costs a
    bounded amount of work and cannot recurse without end.
    """
    size = 0
    budget = _MAX_WEIGHED
    stack = [value]
    while stack and budget > 0:
        budget -= 1
        item = stack.pop()
        kind = type(item)
        if kind is str or kind is bytes:
            size += _TEXT_BYTES + len(item)  # type: ignore[arg-type]
        elif kind in _SCALARS:
            size += _SCALAR_BYTES
        elif kind is dict or (kind not in _SEQUENCES and isinstance(item, Mapping)):
            count = len(item)  # type: ignore[arg-type]
            size += 64 + _ENTRY_BYTES * count
            if count <= budget:
                stack.extend(item.values())  # type: ignore[attr-defined]
            else:
                size += _SCALAR_BYTES * count
        elif kind in _SEQUENCES or isinstance(item, (list, tuple, set, frozenset)):
            count = len(item)  # type: ignore[arg-type]
            size += 56 + _ITEM_BYTES * count
            if count <= budget:
                stack.extend(item)  # type: ignore[arg-type]
            else:
                size += _SCALAR_BYTES * count
        else:
            size += 64  # an arbitrary object: only its presence can be counted
    return size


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

    def _approx_bytes(self) -> int:
        """Estimate the memory this record holds while it is retained (DIAG-016).

        A fixed allowance plus what the record carries: the text of ``message``, and
        the strings, bytes and containers in ``metadata``, ``error`` and ``hint``.
        ``resource`` is shared between records and not counted. It is an estimate for
        bounding a buffer, not an allocator measurement: an arbitrary object counts for
        its presence only.
        """
        fields = self.__dict__
        size = _RECORD_BYTES
        metadata = fields.get("metadata")
        if metadata:
            # The common case inline: a few short strings and numbers.
            for item in metadata.values():
                kind = type(item)
                if kind is str:
                    size += _ENTRY_BYTES + len(item)
                elif kind in _SCALARS:
                    size += _ENTRY_BYTES
                else:
                    size += _ENTRY_BYTES + _weigh(item)
        error = fields.get("error")
        if error:
            size += _weigh(error)
        message = fields.get("message")
        if message:
            size += len(message)
        hint = fields.get("hint")
        if hint:
            size += _weigh(hint)
        return size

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
