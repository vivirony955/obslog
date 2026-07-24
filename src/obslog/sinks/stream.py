"""Stream sink (PRODUCT.md §7, FR-002, CFG-006).

Writes formatted records, one per line, to a text stream (stderr by default). When no
formatter is supplied it auto-detects: a console formatter on a TTY, JSON otherwise.
Writes are serialized with a lock so concurrent emits do not interleave.
"""

from __future__ import annotations

import sys
import threading
from typing import TextIO

from obslog.api.protocols import Formatter
from obslog.core.record import Record
from obslog.formatters._console import ConsoleFormatter
from obslog.formatters._json import JsonFormatter


class Stream:
    """A sink that writes one formatted line per record to a text stream."""

    def __init__(self, *, stream: TextIO | None = None, format: Formatter | None = None) -> None:
        self._stream: TextIO = stream if stream is not None else sys.stderr
        if format is None:
            isatty = getattr(self._stream, "isatty", None)
            is_tty = bool(isatty()) if callable(isatty) else False
            format = ConsoleFormatter() if is_tty else JsonFormatter()
        self._format: Formatter = format
        self._lock = threading.Lock()

    def emit(self, record: Record) -> None:
        line = self._format.format(record)
        with self._lock:
            self._stream.write(line + "\n")
            self._stream.flush()

    def flush(self) -> None:
        with self._lock:
            self._stream.flush()
