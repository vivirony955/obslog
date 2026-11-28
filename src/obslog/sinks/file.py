"""File sink with size-based rotation (PRODUCT.md FR-008, FR-002).

Appends one formatted line per record to a file — deterministic JSON lines by default,
which is what ``python -m obslog`` reads back. For a host with no log collector (an
edge device, an on-premise appliance, a batch job) this is the whole delivery path, so
the file is bounded: at ``max_bytes`` it is rotated to ``<path>.1`` (older generations
shift to ``.2``, ``.3``, …) and only ``backups`` generations are kept.

Every record is flushed as it is written, so a crash loses nothing that was emitted.
Wrap the sink in :class:`~obslog.sinks.batching.Batching` to trade that for throughput:
a batch is written and flushed once.

Rotation assumes one writing process per file. Give each process its own path: a
``{pid}`` in the path is replaced by the id of the writing process, and a process
forked from this one (a worker of a pre-fork server) opens a file of its own
(NFR-MAINT-007). Without ``{pid}`` a forked child keeps appending to the same file;
each line is written whole, but do not combine that with rotation.
"""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import BinaryIO

from obslog.api.protocols import Formatter
from obslog.core import forksafe
from obslog.core.record import Record
from obslog.formatters._json import JsonFormatter


class File:
    """A sink that writes one formatted line per record to a rotating file.

    Args:
        path: File to append to. Missing parent directories are created. ``{pid}``
            in it is replaced by the id of the writing process.
        format: Formatter for each record; deterministic JSON when omitted.
        max_bytes: Rotate before the file would grow past this size. ``0`` never
            rotates.
        backups: Rotated generations to keep (``<path>.1`` is the most recent). ``0``
            keeps none: the file is emptied when it is full.
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        format: Formatter | None = None,
        max_bytes: int = 0,
        backups: int = 5,
    ) -> None:
        if max_bytes < 0:
            raise ValueError(f"max_bytes must be >= 0, got {max_bytes}")
        if backups < 0:
            raise ValueError(f"backups must be >= 0, got {backups}")
        self._template = os.fspath(path)
        self._path = self._resolve()
        self._format: Formatter = format if format is not None else JsonFormatter()
        self._max_bytes = max_bytes
        self._backups = backups
        self._lock = threading.Lock()
        self._file: BinaryIO | None = None
        self._size = 0
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._open()  # fail now, not on the first record, if the path is not writable
        forksafe.track(self)

    @property
    def path(self) -> Path:
        """The file records are appended to."""
        return self._path

    def emit(self, record: Record) -> None:
        self._write((self._format.format(record) + "\n").encode("utf-8"))

    def emit_batch(self, records: Iterable[Record]) -> None:
        """Write several records with a single flush (used by ``Batching``)."""
        fmt = self._format.format
        self._write("".join(fmt(record) + "\n" for record in records).encode("utf-8"))

    def flush(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.flush()

    def close(self) -> None:
        """Close the file. A later record reopens it."""
        with self._lock:
            self._close()

    # -- internals (lock held, except _write which takes it) -----------------

    def _write(self, data: bytes) -> None:
        with self._lock:
            if self._file is None:
                self._open()
            if self._max_bytes and self._size and self._size + len(data) > self._max_bytes:
                self._rotate()
            assert self._file is not None
            self._file.write(data)
            self._file.flush()
            self._size += len(data)

    def _resolve(self) -> Path:
        return Path(self._template.replace("{pid}", str(os.getpid())))

    def _after_fork(self) -> None:
        self._lock = threading.Lock()
        resolved = self._resolve()
        if resolved != self._path:
            # The parent's handle stays the parent's; this process gets its own file.
            self._file = None
            self._path = resolved
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._open()

    def _open(self) -> None:
        # Binary append: exact byte counts, and "\n" stays "\n" on every platform.
        self._file = open(self._path, "ab")  # noqa: SIM115 - held for the sink's life
        self._size = self._file.tell()

    def _close(self) -> None:
        if self._file is not None:
            with contextlib.suppress(OSError):
                self._file.close()
            self._file = None

    def _rotate(self) -> None:
        self._close()  # an open file cannot be renamed on Windows
        try:
            if self._backups == 0:
                self._path.unlink()
            else:
                for generation in range(self._backups - 1, 0, -1):
                    older = Path(f"{self._path}.{generation}")
                    if older.exists():
                        os.replace(older, f"{self._path}.{generation + 1}")
                os.replace(self._path, f"{self._path}.1")
        finally:
            # Keep writing whatever happened: a failed rotation must not stop delivery.
            self._open()
