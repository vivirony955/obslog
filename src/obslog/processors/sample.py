"""Sampling processor (PRODUCT.md FR-004, FR-007).

Head sampling: keep a fraction ``rate`` of what is emitted (returning ``None`` drops a
record). Records at or above ``always`` (ERROR by default) are never dropped, so error
evidence is preserved.

The decision is made **per execution tree**, not per record: every record of a unit of
work shares one verdict, so a kept execution is kept whole and its causal tree stays
intact. The verdict is a pure function of the tree's key, so it is the same in every
process that sees that execution. Records that belong to no execution are sampled one
by one, with an RNG that is injectable for deterministic tests.

To keep full detail for the executions that *fail* rather than for a random fraction,
use the flight recorder instead (``obslog.diagnostics.FlightRecorder``).
"""

from __future__ import annotations

import random
import zlib

from obslog.api.levels import Level
from obslog.core.record import Record

_SCALE = 2**32


class Sample:
    """Keep a fraction of execution trees, always keeping records at/above a level."""

    def __init__(
        self,
        rate: float,
        *,
        always: Level | str | int | None = Level.ERROR,
        rng: random.Random | None = None,
    ) -> None:
        if not 0.0 <= rate <= 1.0:
            raise ValueError(f"sample rate must be between 0.0 and 1.0, got {rate}")
        self._rate = rate
        self._always = None if always is None else int(Level.parse(always))
        self._rng = rng if rng is not None else random.Random()

    def process(self, record: Record) -> Record | None:
        if self._always is not None and record.severity_number >= self._always:
            return record
        tree = record.root_execution or record.execution_id
        if tree is None:
            return record if self._rng.random() < self._rate else None
        # A stable hash, so the verdict does not depend on the process or the run.
        return record if zlib.crc32(tree.encode("utf-8")) / _SCALE < self._rate else None
