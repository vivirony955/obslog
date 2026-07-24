"""In-memory sink (PRODUCT.md §17, FR-020).

Collects emitted records in a list for assertions. Exposed publicly as
``obslog.testing.MemorySink``. ``list.append`` is atomic under the GIL, so concurrent
emits are safe.
"""

from __future__ import annotations

from obslog.core.record import Record


class Memory:
    """A sink that retains every emitted record in :attr:`records`."""

    def __init__(self) -> None:
        self.records: list[Record] = []

    def emit(self, record: Record) -> None:
        self.records.append(record)

    def clear(self) -> None:
        """Discard all retained records."""
        self.records.clear()
