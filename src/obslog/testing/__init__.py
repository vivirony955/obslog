"""Public test helpers (PRODUCT.md §17, FR-020..023).

Testability is a feature (PRIN-009), so this namespace is public API:

- ``MemorySink`` / ``NullSink`` — collect or discard records.
- ``capture()`` — context manager yielding records emitted via the default provider.
- ``null_logger()`` — a logger that discards everything cheaply.
- ``FrozenClock`` / ``SequentialIds`` — deterministic injectables (FR-022).
- ``drill`` — fail each ``operation()`` scope in turn and check that its incident holds
  the evidence you need (``DrillReport``, ``DrillResult``, ``DrillFault``; FR-024).
"""

from __future__ import annotations

from obslog.sinks.memory import Memory as MemorySink
from obslog.sinks.null import Null as NullSink
from obslog.testing.capture import capture, null_logger
from obslog.testing.clock import FrozenClock, SequentialIds
from obslog.testing.drill import DrillFault, DrillReport, DrillResult, drill
from obslog.testing.snapshot import normalize_record, snapshot, snapshot_json

__all__ = [
    "DrillFault",
    "DrillReport",
    "DrillResult",
    "FrozenClock",
    "MemorySink",
    "NullSink",
    "SequentialIds",
    "capture",
    "drill",
    "normalize_record",
    "null_logger",
    "snapshot",
    "snapshot_json",
]
