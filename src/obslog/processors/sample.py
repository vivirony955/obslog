"""Sampling processor (PRODUCT.md FR-004).

Probabilistic head sampling: keep each record with probability ``rate`` (returning
``None`` drops it). Records at or above ``always`` (ERROR by default) are never
dropped, so error evidence is preserved. The RNG is injectable for deterministic
tests.
"""

from __future__ import annotations

import random

from obslog.api.levels import Level
from obslog.core.record import Record


class Sample:
    """Drop a fraction of records, always keeping records at/above a level."""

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
        return record if self._rng.random() < self._rate else None
