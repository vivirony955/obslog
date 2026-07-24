"""Deterministic test doubles for clock and id generation (PRODUCT.md FR-022).

Injecting a ``FrozenClock`` and ``SequentialIds`` into a ``Telemetry`` provider makes
emitted records fully reproducible, which is what snapshot testing (M3) relies on.
"""

from __future__ import annotations

from datetime import datetime, timezone


class FrozenClock:
    """A clock that returns fixed, controllable time values."""

    def __init__(self, *, start: datetime | None = None, monotonic_ns: int = 0) -> None:
        self._now = start if start is not None else datetime(2026, 1, 1, tzinfo=timezone.utc)
        self._mono = monotonic_ns

    def now(self) -> datetime:
        return self._now

    def monotonic_ns(self) -> int:
        return self._mono

    def advance(self, *, seconds: float = 0.0, monotonic_ns: int = 0) -> None:
        """Advance both the wall-clock and monotonic readings."""
        if seconds:
            self._now = datetime.fromtimestamp(self._now.timestamp() + seconds, tz=timezone.utc)
        self._mono += monotonic_ns


class SequentialIds:
    """An id generator that yields deterministic, increasing ids."""

    def __init__(self, *, prefix: str = "id-") -> None:
        self._prefix = prefix
        self._n = 0

    def __call__(self) -> str:
        self._n += 1
        return f"{self._prefix}{self._n}"
