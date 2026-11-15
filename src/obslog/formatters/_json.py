"""Deterministic JSON formatter (PRODUCT.md SCHEMA-005, DIAG-004, NFR-SEC-004).

Serializes a Record to a single compact JSON line. ``sort_keys=True`` makes output
fully deterministic (recursively sorting nested ``metadata``). Encoding is delegated to
:mod:`obslog.core.jsonsafe`, so the line is always strictly valid JSON and a record is
never lost to its content: values ``json`` cannot encode fall back to a deterministic
stand-in (never executing arbitrary code), non-finite floats become strings, and
structures ``json`` rejects (mixed-type keys, cycles) are sanitized instead of raising.
"""

from __future__ import annotations

from obslog.core import jsonsafe
from obslog.core.record import Record


class JsonFormatter:
    """Render a Record as deterministic, machine-readable JSON."""

    def __init__(self, *, sort_keys: bool = True, ensure_ascii: bool = False) -> None:
        self._sort_keys = sort_keys
        self._ensure_ascii = ensure_ascii

    def format(self, record: Record) -> str:
        return jsonsafe.dumps(
            record.to_dict(),
            sort_keys=self._sort_keys,
            ensure_ascii=self._ensure_ascii,
            separators=(",", ":"),
        )
