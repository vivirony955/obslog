"""Deterministic JSON formatter (PRODUCT.md SCHEMA-005, DIAG-004, NFR-SEC-004).

Serializes a Record to a single compact JSON line. ``sort_keys=True`` makes output
fully deterministic (recursively sorting nested ``metadata``). Non-serializable
values fall back to ``repr`` rather than executing arbitrary code.
"""

from __future__ import annotations

import json as _json

from obslog.core.record import Record


def _safe(obj: object) -> str:
    return repr(obj)


class JsonFormatter:
    """Render a Record as deterministic, machine-readable JSON."""

    def __init__(self, *, sort_keys: bool = True, ensure_ascii: bool = False) -> None:
        self._sort_keys = sort_keys
        self._ensure_ascii = ensure_ascii

    def format(self, record: Record) -> str:
        return _json.dumps(
            record.to_dict(),
            sort_keys=self._sort_keys,
            ensure_ascii=self._ensure_ascii,
            separators=(",", ":"),
            default=_safe,
        )
