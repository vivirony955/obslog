"""Enrichment processor (PRODUCT.md §7).

Adds static fields to a record's ``metadata`` without overwriting values already
present. Useful for attaching constant context (build id, region, …) to every record.
"""

from __future__ import annotations

from dataclasses import replace

from obslog.core.record import Record


class Enrich:
    """Add static ``metadata`` fields, never overwriting existing keys."""

    def __init__(self, **fields: object) -> None:
        self._fields = fields

    def process(self, record: Record) -> Record:
        if not self._fields:
            return record
        metadata = dict(record.metadata) if record.metadata is not None else {}
        added = False
        for key, value in self._fields.items():
            if key not in metadata:
                metadata[key] = value
                added = True
        return replace(record, metadata=metadata) if added else record
