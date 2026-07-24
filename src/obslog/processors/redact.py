"""Redaction processor (PRODUCT.md NFR-SEC-001, NFR-SEC-002).

Masks values whose key matches a denylist, recursively, within the application-owned
namespaces (``metadata`` and ``hint``). Reserved fields are not key-scrubbed. Because
the processor runs inside a :class:`~obslog.sinks.pipeline.Pipeline` before any
formatter/exporter, secrets never reach an external system.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from obslog.core.record import Record


class Redact:
    """Mask denylisted keys (case-insensitive by default) in ``metadata`` and ``hint``."""

    def __init__(
        self, keys: Iterable[str], *, mask: str = "***", case_sensitive: bool = False
    ) -> None:
        self._case_sensitive = case_sensitive
        self._keys = {k if case_sensitive else k.lower() for k in keys}
        self._mask = mask

    def process(self, record: Record) -> Record:
        if record.metadata is None and record.hint is None:
            return record
        metadata = self._scrub_mapping(record.metadata) if record.metadata is not None else None
        hint = self._scrub_mapping(record.hint) if record.hint is not None else None
        return replace(record, metadata=metadata, hint=hint)

    def _matches(self, key: object) -> bool:
        norm = str(key) if self._case_sensitive else str(key).lower()
        return norm in self._keys

    def _scrub_mapping(self, mapping: Mapping[str, object]) -> dict[str, object]:
        return {k: (self._mask if self._matches(k) else self._scrub(v)) for k, v in mapping.items()}

    def _scrub(self, value: object) -> object:
        if isinstance(value, Mapping):
            return self._scrub_mapping(value)
        if isinstance(value, (list, tuple)) and not isinstance(value, (str, bytes)):
            scrubbed: Sequence[object] = [self._scrub(item) for item in value]
            return tuple(scrubbed) if isinstance(value, tuple) else list(scrubbed)
        return value
