"""Crash ring: the last records of a process, in a file that outlives it (PRODUCT.md DIAG-018).

The flight recorder keeps its evidence in memory, so a process that is killed — by
``SIGKILL``, the out-of-memory killer, a segfault in an extension — takes it along, and
those are exactly the failures that log no error first. :class:`CrashRing` is a sink
that also writes every record it receives into a fixed-size, memory-mapped file used as
a ring. Writing to a mapping is a copy into memory the operating system owns, so what
was written is in the file when the process dies, however it dies. (A power loss can
still lose what the system had not yet written to disk; ``sync_on_error`` narrows that
window for the records that matter most.)

After the fact, :func:`read_ring` recovers the records, and ``python -m obslog recover``
turns them into incidents — including one for the last moments before the end, which
is often the only evidence of a kill.

The file format is a header and a data region holding framed entries::

    header  b"OBSLRNG1" | version u32 | header size u32 | data size u64 | head u64
            | next sequence u64 | pid u64
    entry   b"\\x1eOR1" | sequence u64 | length u32 | crc32 u32 | JSON (length bytes)

The reader does not trust the head: it scans the data region for entry markers and
keeps every entry whose checksum is right, in sequence order. An entry the process was
killed in the middle of writing, or that a newer one partly overwrote, fails its
checksum and is skipped. JSON never contains the marker's first byte (``0x1e`` is
escaped in JSON strings), so a marker inside a payload cannot be mistaken for an entry.

Standard library only; no thread; one lock held for a memory copy per record.
"""

from __future__ import annotations

import contextlib
import json
import mmap
import os
import struct
import threading
import time
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from obslog.api.levels import Level
from obslog.core import forksafe, jsonsafe
from obslog.core.notices import Notices
from obslog.core.record import Record

_MAGIC = b"OBSLRNG1"
_VERSION = 1
_HEADER = struct.Struct("<8sIIQQQQ")  # magic, version, header size, data, head, seq, pid
_HEADER_SIZE = 64
_ENTRY_MARK = b"\x1eOR1"
_ENTRY = struct.Struct("<4sQII")  # mark, sequence, length, crc32
_ERROR = int(Level.ERROR)
#: Smallest ring worth having: room for a few dozen typical records.
_MIN_BYTES = 16 * 1024
_DEFAULT_BYTES = 4 * 1024 * 1024
#: Seconds between two syncs to disk triggered by error records.
_SYNC_INTERVAL = 1.0


def _resolve(template: str) -> Path:
    return Path(template.replace("{pid}", str(os.getpid())))


class CrashRing:
    """A sink that keeps the most recent records in a memory-mapped ring file.

    Args:
        path: The ring file. ``{pid}`` in it is replaced by the id of the writing
            process. If a ring is already there — from a previous run that may have
            crashed — it is moved to ``<path>.prev`` first, not overwritten.
        size: Bytes of record data the ring holds; the oldest records are overwritten
            when it is full. 4 MiB holds roughly 5,000 to 10,000 typical records.
        sync_on_error: When a record at ``ERROR`` or above is written, ask the system
            to write the ring to disk (at most once a second), so that the evidence of
            a failure also survives a power loss shortly after it.

    Put it beside the flight recorder, at the capture level, so it holds the same
    detail the recorder retains::

        obslog.configure(
            level="DEBUG",
            sinks=[FlightRecorder(Stream()), CrashRing("/var/lib/app/black-box.ring")],
        )

    It costs a serialization and a memory copy per record (a few microseconds). In a
    process forked from this one the child writes a ring of its own: the path with
    ``{pid}`` filled in, or ``<path>.<pid>`` when the path has none (NFR-MAINT-007).
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        size: int = _DEFAULT_BYTES,
        sync_on_error: bool = True,
    ) -> None:
        if size < _MIN_BYTES:
            raise ValueError(f"size must be >= {_MIN_BYTES}, got {size}")
        self._template = os.fspath(path)
        self._size = size
        self._sync_on_error = sync_on_error
        self._notices = Notices()
        self._counters = {"written": 0, "wrapped": 0, "oversize": 0, "failed": 0}
        self._lock = threading.Lock()
        self._map: mmap.mmap | None = None
        self._file: BinaryIO | None = None
        self._head = 0
        self._seq = 1
        self._last_sync = 0.0
        self._open(_resolve(self._template))
        forksafe.track(self)

    @property
    def path(self) -> Path:
        """The ring file being written."""
        return self._path

    # -- Sink protocol -------------------------------------------------------

    def emit(self, record: Record) -> None:
        payload = jsonsafe.dumps(record.to_dict(), separators=(",", ":")).encode("utf-8")
        need = _ENTRY.size + len(payload)
        if need > self._size:
            with self._lock:
                self._counters["oversize"] += 1
            return
        sync = False
        with self._lock:
            ring = self._map
            if ring is None:
                return  # closed
            head = self._head
            if head + need > self._size:
                head = 0
                self._counters["wrapped"] += 1
            seq = self._seq
            crc = zlib.crc32(payload, zlib.crc32(struct.pack("<QI", seq, len(payload))))
            offset = _HEADER_SIZE + head
            ring[offset : offset + _ENTRY.size] = _ENTRY.pack(_ENTRY_MARK, seq, len(payload), crc)
            ring[offset + _ENTRY.size : offset + need] = payload
            self._head = head + need
            self._seq = seq + 1
            self._write_header(ring)
            self._counters["written"] += 1
            if self._sync_on_error and record.severity_number >= _ERROR:
                now = time.monotonic()
                if now - self._last_sync >= _SYNC_INTERVAL:
                    self._last_sync = now
                    sync = True
        if sync:
            self._sync()

    def flush(self) -> None:
        """Ask the system to write the ring to disk."""
        self._sync()

    def close(self) -> None:
        """Write the ring to disk and release it. Later records are not written."""
        with self._lock:
            ring, self._map = self._map, None
            handle, self._file = self._file, None
        if ring is not None:
            with contextlib.suppress(Exception):
                ring.flush()
            ring.close()
        if handle is not None:
            handle.close()

    def stats(self) -> dict[str, int]:
        """Return ``written``, ``wrapped`` (times the ring went round), ``oversize``
        (records larger than the ring, not written) and ``failed`` (syncs that failed)."""
        with self._lock:
            return dict(self._counters)

    # -- internals -------------------------------------------------------------

    def _open(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > 0:
            # The previous run's ring is the evidence of how it ended: keep it.
            os.replace(path, f"{path}.prev")
        handle = open(path, "w+b")  # noqa: SIM115 - held for the sink's life
        try:
            handle.truncate(_HEADER_SIZE + self._size)
            ring = mmap.mmap(handle.fileno(), _HEADER_SIZE + self._size)
        except BaseException:
            handle.close()
            raise
        self._path = path
        self._file = handle
        self._map = ring
        self._head = 0
        self._seq = 1
        self._write_header(ring)

    def _write_header(self, ring: mmap.mmap) -> None:
        ring[: _HEADER.size] = _HEADER.pack(
            _MAGIC, _VERSION, _HEADER_SIZE, self._size, self._head, self._seq, os.getpid()
        )

    def _sync(self) -> None:
        ring = self._map
        if ring is None:
            return
        try:
            ring.flush()
        except (OSError, ValueError) as exc:  # ValueError: closed concurrently
            with self._lock:
                self._counters["failed"] += 1
            self._notices("sync", f"crash ring sync failed: {type(exc).__name__}: {exc}")

    def _after_fork(self) -> None:
        # The mapping is shared with the parent: writing to it would corrupt its ring.
        self._lock = threading.Lock()
        self._map = None
        self._file = None
        template = self._template
        if "{pid}" not in template:
            template = f"{template}.{{pid}}"
        try:
            self._open(_resolve(template))
        except OSError as exc:
            self._notices("open", f"crash ring could not open: {type(exc).__name__}: {exc}")


def _entries(data: bytes) -> Iterator[tuple[int, bytes]]:
    """Yield ``(sequence, payload)`` for every intact entry in a data region."""
    position = 0
    end = len(data)
    while True:
        start = data.find(_ENTRY_MARK, position)
        if start < 0 or start + _ENTRY.size > end:
            return
        _, seq, length, crc = _ENTRY.unpack_from(data, start)
        body = start + _ENTRY.size
        if body + length <= end:
            payload = data[body : body + length]
            if zlib.crc32(payload, zlib.crc32(struct.pack("<QI", seq, length))) == crc:
                yield seq, payload
                position = body + length
                continue
        position = start + 1  # not an intact entry: look for the next marker


def read_ring(path: str | os.PathLike[str]) -> list[Record]:
    """Recover the records in a crash ring, oldest first (DIAG-018).

    Works on the file of a process that is still running, that exited, or that was
    killed. Entries that are damaged or were partly overwritten are skipped. Raises
    ``ValueError`` when the file is not a crash ring.
    """
    raw = Path(path).read_bytes()
    if len(raw) < _HEADER.size or raw[:8] != _MAGIC:
        raise ValueError(f"{os.fspath(path)} is not an obslog crash ring")
    _, version, header_size, data_size, _, _, _ = _HEADER.unpack_from(raw)
    if version != _VERSION:
        raise ValueError(f"unsupported crash ring version {version}")
    data = raw[header_size : header_size + data_size]
    found = sorted(_entries(data))
    records: list[Record] = []
    for _, payload in found:
        with contextlib.suppress(ValueError):
            records.append(Record.from_dict(_loads(payload)))
    return records


def _loads(payload: bytes) -> dict[str, object]:
    data = json.loads(payload.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    return data
