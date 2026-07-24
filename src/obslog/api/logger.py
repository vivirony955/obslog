"""The Logger facade (PRODUCT.md §10, FR-001, API-001..018).

The Logger is the immutable front-end users hold. It gates on level *before*
constructing a Record or evaluating lazy fields (PRIN-005), assembles a typed Record
from explicit/bound/ambient fields with deterministic precedence (CTX-003), and
dispatches it to a ``Provider``. ``bind`` returns a new Logger; the receiver is never
mutated (API-014). The Logger imports no concrete sinks/formatters — it depends only
on the ``Provider`` protocol (ADR-0001 layering rule).
"""

from __future__ import annotations

import traceback
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from obslog.api.levels import Level
from obslog.api.protocols import Provider
from obslog.core.context import context as _context
from obslog.core.context import get_context
from obslog.core.lazy import Lazy
from obslog.core.record import SCHEMA_VERSION, Record

# Reserved field names a caller may promote from kwargs/context onto the Record.
# SDK-managed fields (timestamp, severity, module, …) are intentionally excluded so
# user input cannot clobber them (SCHEMA-003).
_PROMOTABLE = frozenset(
    {
        "component",
        "message",
        "request_id",
        "trace_id",
        "span_id",
        "execution_id",
        "parent_execution",
        "operation",
        "phase",
        "error",
        "error_code",
        "tags",
        "hint",
        "duration_ns",
    }
)


def _opt_str(d: Mapping[str, object], key: str) -> str | None:
    value = d.get(key)
    return None if value is None else str(value)


def _error_to_dict(exc: BaseException) -> dict[str, object]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "stack": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }


class _Operation:
    """Handle yielded by :meth:`Logger.operation` for attaching evidence."""

    __slots__ = ("execution_id", "fields")

    def __init__(self, execution_id: str) -> None:
        self.execution_id = execution_id
        self.fields: dict[str, object] = {}

    def set(self, **fields: object) -> _Operation:
        """Attach fields to be included in the operation's completion record."""
        self.fields.update(fields)
        return self


class Logger:
    """Immutable structured logger bound to a provider and a logical name."""

    __slots__ = ("_bound", "_name", "_provider")

    def __init__(self, provider: Provider, name: str, bound: Mapping[str, object]) -> None:
        self._provider = provider
        self._name = name
        self._bound = bound

    # -- context binding (immutable) ---------------------------------------

    def bind(self, **fields: object) -> Logger:
        """Return a new logger with ``fields`` added to its bound context (API-014)."""
        return Logger(self._provider, self._name, {**self._bound, **fields})

    def try_unbind(self, *keys: str) -> Logger:
        """Return a new logger without ``keys``; missing keys are ignored (API-004)."""
        bound = {k: v for k, v in self._bound.items() if k not in keys}
        return Logger(self._provider, self._name, bound)

    # -- emission ----------------------------------------------------------

    def trace(self, event: str, /, **fields: object) -> None:
        """Emit a TRACE-level record."""
        self._emit(Level.TRACE, event, fields)

    def debug(self, event: str, /, **fields: object) -> None:
        """Emit a DEBUG-level record."""
        self._emit(Level.DEBUG, event, fields)

    def info(self, event: str, /, **fields: object) -> None:
        """Emit an INFO-level record."""
        self._emit(Level.INFO, event, fields)

    def warning(self, event: str, /, **fields: object) -> None:
        """Emit a WARNING-level record."""
        self._emit(Level.WARNING, event, fields)

    def error(
        self,
        event: str,
        /,
        *,
        error: object | None = None,
        error_code: str | None = None,
        **fields: object,
    ) -> None:
        """Emit an ERROR-level record, optionally with an exception and stable code."""
        if error is not None:
            fields["error"] = error
        if error_code is not None:
            fields["error_code"] = error_code
        self._emit(Level.ERROR, event, fields)

    def critical(
        self,
        event: str,
        /,
        *,
        error: object | None = None,
        error_code: str | None = None,
        **fields: object,
    ) -> None:
        """Emit a CRITICAL-level record, optionally with an exception and stable code."""
        if error is not None:
            fields["error"] = error
        if error_code is not None:
            fields["error_code"] = error_code
        self._emit(Level.CRITICAL, event, fields)

    def log(self, level: Level | str | int, event: str, /, **fields: object) -> None:
        """Emit a record at an explicit level (API-003)."""
        self._emit(Level.parse(level), event, fields)

    # -- operations (provisional surface, stable concept; API-006) ---------

    @contextmanager
    def operation(
        self, name: str, /, *, phase: str | None = None, **fields: object
    ) -> Iterator[_Operation]:
        """Scope an operation: auto duration, causal linkage, and error capture.

        Generates a child ``execution_id``, links ``parent_execution`` from the
        current ambient context (CTX-004), and on exit emits a completion record
        (INFO on success, ERROR on exception) carrying ``duration_ns``. Exceptions are
        re-raised unchanged.
        """
        provider = self._provider
        op_id = provider.new_id()
        parent = get_context().get("execution_id")
        ambient: dict[str, object] = {"execution_id": op_id, "operation": name}
        if parent is not None:
            ambient["parent_execution"] = parent
        if phase is not None:
            ambient["phase"] = phase
        op = _Operation(op_id)
        start = provider.monotonic_ns()
        with _context(**ambient):
            try:
                yield op
            except BaseException as exc:
                duration = provider.monotonic_ns() - start
                completion = {**fields, **op.fields, "error": exc, "duration_ns": duration}
                self._emit(Level.ERROR, name, completion)
                raise
            else:
                duration = provider.monotonic_ns() - start
                completion = {**fields, **op.fields, "duration_ns": duration}
                self._emit(Level.INFO, name, completion)

    # -- internals ---------------------------------------------------------

    def _emit(self, level: Level, event: str, call_fields: Mapping[str, object]) -> None:
        provider = self._provider
        if not provider.is_enabled(level):
            return
        provider.emit(self._build(provider, level, event, call_fields))

    def _build(
        self, provider: Provider, level: Level, event: str, call_fields: Mapping[str, object]
    ) -> Record:
        # Precedence (lowest to highest): ambient context, bound context, call fields (CTX-003).
        merged: dict[str, object] = {}
        merged.update(get_context())
        merged.update(self._bound)
        merged.update(call_fields)

        reserved: dict[str, object] = {}
        metadata: dict[str, object] = {}
        for key, value in merged.items():
            if isinstance(value, Lazy):
                value = value.evaluate()
            if value is None:
                continue
            if key in _PROMOTABLE:
                reserved[key] = value
            else:
                metadata[key] = value

        error_code = _opt_str(reserved, "error_code")
        error_dict = self._coerce_error(reserved.get("error"), error_code)
        tags = self._coerce_tags(reserved.get("tags"))
        hint_obj = reserved.get("hint")
        hint = dict(hint_obj) if isinstance(hint_obj, Mapping) else None
        duration_obj = reserved.get("duration_ns")
        duration_ns: int | None = None
        if isinstance(duration_obj, int) and not isinstance(duration_obj, bool):
            duration_ns = duration_obj

        return Record(
            schema_version=SCHEMA_VERSION,
            timestamp=provider.now().isoformat(),
            timestamp_monotonic_ns=provider.monotonic_ns(),
            event=str(event),
            message=_opt_str(reserved, "message"),
            level=level.severity_text,
            severity_number=level.severity_number,
            severity_text=level.severity_text,
            component=_opt_str(reserved, "component"),
            module=self._name,
            execution_id=_opt_str(reserved, "execution_id"),
            request_id=_opt_str(reserved, "request_id"),
            trace_id=_opt_str(reserved, "trace_id"),
            span_id=_opt_str(reserved, "span_id"),
            parent_execution=_opt_str(reserved, "parent_execution"),
            operation=_opt_str(reserved, "operation"),
            phase=_opt_str(reserved, "phase"),
            duration_ns=duration_ns,
            error=error_dict,
            error_code=error_code,
            tags=tags,
            metadata=metadata or None,
            hint=hint,
            # Shared by reference (read-only, replaced-not-mutated on reconfigure) to
            # keep the hot path allocation-light (NFR-PERF-003).
            resource=provider.resource,
        )

    @staticmethod
    def _coerce_error(value: object, error_code: str | None) -> dict[str, object] | None:
        if isinstance(value, BaseException):
            error_dict = _error_to_dict(value)
        elif isinstance(value, Mapping):
            error_dict = dict(value)
        else:
            return None
        if error_code is not None and "code" not in error_dict:
            error_dict["code"] = error_code
        return error_dict

    @staticmethod
    def _coerce_tags(value: object) -> tuple[str, ...] | None:
        if value is None:
            return None
        if isinstance(value, (list, tuple, set, frozenset)):
            return tuple(str(item) for item in value)
        return (str(value),)
