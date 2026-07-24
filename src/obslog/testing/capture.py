"""Capture helpers (PRODUCT.md §17, FR-020).

``capture()`` temporarily redirects the default provider to an in-memory sink (at a
low threshold so everything is recorded), yields the list of captured records, and
restores the previous configuration on exit — so logs emitted via ``get_logger``
during the block can be asserted on. ``null_logger()`` returns a logger that discards
everything cheaply.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from obslog.core.record import Record
from obslog.sinks.memory import Memory
from obslog.sinks.null import Null

if TYPE_CHECKING:
    from obslog.api.logger import Logger


@contextmanager
def capture(*, level: str | int = "TRACE") -> Iterator[list[Record]]:
    """Capture records emitted via the default provider within the ``with`` block."""
    from obslog.core.provider import _coerce_threshold, _get_default

    provider = _get_default()
    memory = Memory()
    state = provider._snapshot()
    provider._swap(threshold=_coerce_threshold(level), sinks=[memory])
    try:
        yield memory.records
    finally:
        provider._restore(state)


def null_logger() -> Logger:
    """Return a logger that discards all records at near-zero cost."""
    from obslog.core.provider import Telemetry

    # Threshold above CRITICAL (24) disables every level, so nothing is built.
    return Telemetry(level=25, sinks=[Null()]).get_logger("null")
