"""Rate-limited notices on stderr (PRODUCT.md NFR-MAINT-004, NFR-MAINT-006).

The SDK cannot report its own failures through itself, so it says so on stderr. A thing
that fails usually keeps failing — once per record — so the first failure is reported at
once and after that at most one line every few seconds, carrying the number of failures
in between. A notice never raises.
"""

from __future__ import annotations

import contextlib
import sys
import threading
import time

from obslog.core import forksafe

#: Seconds between two notices about the same thing.
NOTICE_INTERVAL = 5.0


class Notices:
    """Print ``[obslog] <text>`` on stderr, at most once per ``interval`` for each key."""

    def __init__(self, interval: float = NOTICE_INTERVAL) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        # key -> [earliest time of the next notice, failures since the last]
        self._state: dict[str, list[float]] = {}
        forksafe.track(self)

    def __call__(self, key: str, text: str) -> None:
        now = time.monotonic()
        with self._lock:
            state = self._state.setdefault(key, [0.0, 0.0])
            if now < state[0]:
                state[1] += 1
                return
            unreported = int(state[1])
            state[0] = now + self._interval
            state[1] = 0
        more = f" (and {unreported} more since the last notice)" if unreported else ""
        with contextlib.suppress(Exception):
            print(f"[obslog] {text}{more}", file=sys.stderr)

    def _after_fork(self) -> None:
        self._lock = threading.Lock()
