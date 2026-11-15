"""Time source (PRODUCT.md NFR-MAINT-003, EXT-007).

The clock is injectable so tests can freeze time for reproducible records. The
default ``SystemClock`` provides UTC wall-clock time plus a monotonic reading for
ordering and duration math.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

_SECOND_NS = 1_000_000_000


class SystemClock:
    """Default clock: UTC wall-clock time and a monotonic nanosecond counter."""

    def __init__(self) -> None:
        # (unix second, that second formatted) - replaced as one tuple, so a reader on
        # another thread always sees a matching pair.
        self._second: tuple[int, str] = (-1, "")

    def now(self) -> datetime:
        """Return the current time as a timezone-aware UTC ``datetime``."""
        return datetime.now(timezone.utc)

    def monotonic_ns(self) -> int:
        """Return a monotonic clock reading in nanoseconds."""
        return time.monotonic_ns()

    def timestamp(self) -> str:
        """Return the current UTC time as an ISO-8601 string (the hot path).

        The same instant ``now().isoformat()`` would give, at about a third of the cost:
        the date and time down to the second are formatted once per second and reused.
        The fractional part is always written, so every timestamp has the same width
        and timestamps sort correctly as text. Optional: a clock without this method is
        asked for ``now()`` instead.
        """
        seconds, nanos = divmod(time.time_ns(), _SECOND_NS)
        cached = self._second
        if cached[0] != seconds:
            cached = self._second = (
                seconds,
                time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)),
            )
        return f"{cached[1]}.{nanos // 1000:06d}+00:00"
