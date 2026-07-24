"""Error-code validation processor (PRODUCT.md DIAG-003).

``CheckCodes`` validates a record's ``error_code`` against an application
:class:`~obslog.diagnostics.codes.CodeRegistry` and can annotate the record's ``hint``
with the registered code's ``category``/``retryable`` metadata. It is an ordinary
processor, so it runs inside a :class:`~obslog.sinks.pipeline.Pipeline`.
"""

from __future__ import annotations

import warnings
from dataclasses import replace

from obslog.core.record import Record
from obslog.diagnostics.codes import CodeRegistry, UnknownErrorCode

_ON_UNKNOWN = ("ignore", "warn", "raise")


class CheckCodes:
    """Validate (and optionally annotate) records against a code registry."""

    def __init__(
        self, registry: CodeRegistry, *, on_unknown: str = "ignore", annotate: bool = False
    ) -> None:
        if on_unknown not in _ON_UNKNOWN:
            raise ValueError(f"on_unknown must be one of {_ON_UNKNOWN}, got {on_unknown!r}")
        self._registry = registry
        self._on_unknown = on_unknown
        self._annotate = annotate

    def process(self, record: Record) -> Record:
        code = record.error_code
        if code is None:
            return record

        entry = self._registry.get(code)
        if entry is None:
            if self._on_unknown == "raise":
                raise UnknownErrorCode(code)
            if self._on_unknown == "warn":
                warnings.warn(f"unregistered error_code {code!r}", stacklevel=2)
            return record

        if not self._annotate:
            return record

        merged = dict(record.hint) if record.hint is not None else {}
        if entry.category is not None and "category" not in merged:
            merged["category"] = entry.category
        if entry.retryable is not None and "retryable" not in merged:
            merged["retryable"] = entry.retryable
        if merged == record.hint:
            return record
        return replace(record, hint=merged)
