"""The Logger facade (PRODUCT.md §10, FR-001, API-001..018).

The Logger is the immutable front-end users hold. It gates on level *before*
constructing a Record or evaluating lazy fields (PRIN-005), assembles a typed Record
from explicit/bound/ambient fields with deterministic precedence (CTX-003), and
dispatches it to a ``Provider``. ``bind`` returns a new Logger; the receiver is never
mutated (API-014). The Logger imports no concrete sinks/formatters — it depends only
on the ``Provider`` protocol (ADR-0001 layering rule).
"""

from __future__ import annotations

import os
import sys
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
        "root_execution",
        "operation",
        "phase",
        "error",
        "error_code",
        "tags",
        "hint",
        "duration_ns",
    }
)


#: Promotable fields whose Record type is a string.
_STRING_FIELDS = frozenset(
    {
        "component",
        "message",
        "request_id",
        "trace_id",
        "span_id",
        "execution_id",
        "parent_execution",
        "root_execution",
        "operation",
        "phase",
        "error_code",
    }
)
#: The keys the Record schema allows inside ``error``.
_ERROR_KEYS = frozenset({"type", "message", "stack", "code"})
_LEVEL_TEXT = {level: level.name for level in Level}

_internal_prefixes: tuple[str, ...] | None = None


def _error_to_dict(exc: BaseException) -> dict[str, object]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "stack": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }


def _evaluate(value: Lazy) -> object:
    """Evaluate a lazy field; a failure becomes evidence, never an exception (API-019)."""
    try:
        return value.evaluate()
    except Exception as exc:
        return f"<lazy field failed: {type(exc).__name__}: {exc}>"


def _find_caller() -> tuple[str, dict[str, object]] | None:
    """Return (function, caller) for the first frame outside the SDK's own plumbing."""
    global _internal_prefixes
    prefixes = _internal_prefixes
    if prefixes is None:
        # Compared against ``co_filename``, so derive them from code objects too.
        package = os.path.dirname(os.path.dirname(_find_caller.__code__.co_filename))
        found = [package + os.sep, contextmanager.__code__.co_filename]
        stdlib_logging = sys.modules.get("logging")
        if stdlib_logging is not None and stdlib_logging.__file__ is not None:
            found.append(os.path.dirname(stdlib_logging.__file__) + os.sep)
        prefixes = _internal_prefixes = tuple(found)
    get_frame = getattr(sys, "_getframe", None)
    frame = get_frame(1) if get_frame is not None else None
    while frame is not None:
        code = frame.f_code
        if not code.co_filename.startswith(prefixes):
            function = str(getattr(code, "co_qualname", code.co_name))
            return function, {
                "file": code.co_filename,
                "line": frame.f_lineno,
                "function": function,
            }
        frame = frame.f_back
    return None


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

        A nested scope also carries ``root_execution``, the id of the root of its
        causal tree (CTX-006), so the whole unit of work can be grouped from any one
        record even when an enclosing scope has not emitted anything yet.
        """
        provider = self._provider
        op_id = provider.new_id()
        current = get_context()
        parent = current.get("execution_id")
        ambient: dict[str, object] = {"execution_id": op_id, "operation": name}
        if parent is not None:
            ambient["parent_execution"] = parent
            if current.get("root_execution") is None:
                # The enclosing execution is the root; deeper scopes inherit this.
                ambient["root_execution"] = parent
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
        ambient = get_context()
        bound = self._bound
        merged: Mapping[str, object] = (
            {**ambient, **bound, **call_fields} if ambient or bound else call_fields
        )

        text = _LEVEL_TEXT[level]
        # Only fields that are set are stored; the rest resolve to their class default
        # (see ``Record._of``). This keeps a record cheap to build and to retain.
        fields: dict[str, object] = {
            "schema_version": SCHEMA_VERSION,
            "timestamp": provider.timestamp(),
            "timestamp_monotonic_ns": provider.monotonic_ns(),
            "event": event if type(event) is str else str(event),
            "level": text,
            "severity_number": int(level),
            "severity_text": text,
            "module": self._name,
            # Shared by reference (read-only, replaced-not-mutated on reconfigure) to
            # keep the hot path allocation-light (NFR-PERF-003).
            "resource": provider.resource,
        }
        metadata: dict[str, object] = {}
        error: object = None
        for key, value in merged.items():
            if isinstance(value, Lazy):
                value = _evaluate(value)
            if value is None:
                continue
            if key not in _PROMOTABLE:
                metadata[key] = value
            elif key in _STRING_FIELDS:
                fields[key] = value if type(value) is str else str(value)
            elif key == "error":
                error = value  # needs error_code, which may come later in the loop
            elif key == "tags":
                fields[key] = self._coerce_tags(value)
            elif key == "hint":
                if isinstance(value, Mapping):
                    fields[key] = dict(value)
            elif isinstance(value, int) and not isinstance(value, bool):
                fields[key] = value  # duration_ns

        if error is not None:
            fields["error"] = self._coerce_error(error, fields.get("error_code"), metadata)
        if metadata:
            fields["metadata"] = metadata
        if provider.capture_caller:
            located = _find_caller()
            if located is not None:
                fields["function"], fields["caller"] = located
        return Record._of(fields)

    @staticmethod
    def _coerce_error(
        value: object, error_code: object, metadata: dict[str, object]
    ) -> dict[str, object]:
        """Shape ``value`` into the Record's ``error`` object (SCHEMA-001).

        An exception is rendered with its traceback. A mapping keeps the keys the
        schema defines; anything else it holds moves to ``metadata`` under
        ``error.<key>`` rather than being lost or breaking the published contract.
        Any other value becomes the message.
        """
        error_dict: dict[str, object]
        if isinstance(value, BaseException):
            error_dict = _error_to_dict(value)
        elif isinstance(value, Mapping):
            error_dict = {
                "type": str(value.get("type", "Error")),
                "message": str(value.get("message", "")),
            }
            for key, item in value.items():
                if item is None or key in ("type", "message"):
                    continue
                if key in _ERROR_KEYS:
                    error_dict[key] = str(item)
                else:
                    metadata.setdefault(f"error.{key}", item)
        else:
            error_dict = {"type": "Error", "message": str(value)}
        if error_code is not None and "code" not in error_dict:
            error_dict["code"] = error_code
        return error_dict

    @staticmethod
    def _coerce_tags(value: object) -> tuple[str, ...]:
        if isinstance(value, (set, frozenset)):
            # A set has no order of its own; sort so output is deterministic (SCHEMA-005).
            return tuple(sorted({str(item) for item in value}))
        if isinstance(value, (list, tuple)):
            # Tags are a set of labels (the schema requires unique items); keep the
            # caller's order and drop repeats.
            return tuple(dict.fromkeys(str(item) for item in value))
        return (str(value),)
