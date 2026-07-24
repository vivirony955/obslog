"""Time source (PRODUCT.md NFR-MAINT-003, EXT-007).

The clock is injectable so tests can freeze time for reproducible records. The
default ``SystemClock`` provides UTC wall-clock time plus a monotonic reading for
ordering and duration math.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone


class SystemClock:
    """Default clock: UTC wall-clock time and a monotonic nanosecond counter."""

    def now(self) -> datetime:
        """Return the current time as a timezone-aware UTC ``datetime``."""
        return datetime.now(timezone.utc)

    def monotonic_ns(self) -> int:
        """Return a monotonic clock reading in nanoseconds."""
        return time.monotonic_ns()
