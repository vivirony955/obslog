"""Null sink (PRODUCT.md §17, FR-020).

Discards every record. Useful for silencing output and for performance baselines.
"""

from __future__ import annotations

from obslog.core.record import Record


class Null:
    """A sink that discards all records."""

    def emit(self, record: Record) -> None:
        return None
