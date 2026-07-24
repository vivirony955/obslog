"""Correlation id generation (PRODUCT.md API-008, NFR-MAINT-003, EXT-007).

The default generator produces opaque, time-sortable ids: a hex-encoded nanosecond
timestamp prefix (lexicographically sortable by creation time) followed by random
bytes for uniqueness. The generator is injectable so tests can make ids
deterministic.
"""

from __future__ import annotations

import os
import time


def default_id_generator() -> str:
    """Return a new opaque, lexicographically time-sortable id."""
    return f"{time.time_ns():016x}{os.urandom(8).hex()}"
