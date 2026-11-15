"""Reading stored records back (PRODUCT.md FR-030..032).

Evidence usually outlives the process that emitted it: it sits in a file, a container's
log, a log store. These functions turn stored JSON lines back into Records and run the
same analysis the flight recorder runs live — so incidents can be built from logs you
already have, after the fact, on another machine.

- :func:`read_records` — parse JSON lines into Records, tolerating what real log files
  contain (blank lines, lines from other programs, a collector's prefix or wrapper).
- :func:`find_incidents` — replay records through a flight recorder and return every
  incident, in its final form.
- :func:`summarize` — count what a log contains and list the executions that failed.

Nothing here interprets application data, and nothing calls a model (PRIN-002,
PRIN-008).
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping
from typing import Any, Callable

from obslog.api.levels import Level
from obslog.core.record import Record
from obslog.diagnostics.incident import Incident
from obslog.diagnostics.recorder import FlightRecorder

_ERROR = int(Level.ERROR)


def _decode(text: str) -> dict[str, object] | None:
    """Return the JSON object in ``text``, or ``None`` if there is none.

    Tolerates a prefix in front of the object (``kubectl logs --timestamps``, the CRI
    log format) and Docker's ``json-file`` wrapper, whose ``log`` key holds the line.
    """
    start = text.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(text[start:])
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    wrapped = data.get("log")
    if "event" not in data and isinstance(wrapped, str):
        return _decode(wrapped)
    return data


def parse_line(line: str | bytes) -> Record | None:
    """Parse one stored line into a Record; ``None`` for a blank line.

    Raises ``ValueError`` when the line holds no JSON object or the object is not a
    valid record.
    """
    text = line.decode("utf-8", "replace") if isinstance(line, bytes) else line
    text = text.strip()
    if not text:
        return None
    data = _decode(text)
    if data is None:
        raise ValueError("not a JSON object")
    return Record.from_dict(data)


def _parse(
    items: Iterable[str | bytes | Mapping[str, object]], strict: bool, name: str
) -> Iterator[Record]:
    for number, item in enumerate(items, 1):
        try:
            record = Record.from_dict(item) if isinstance(item, Mapping) else parse_line(item)
        except ValueError as exc:
            if strict:
                raise ValueError(f"{name}:{number}: {exc}") from None
            continue  # a line from another program, or a damaged one
        if record is not None:
            yield record


def read_records(
    source: str | os.PathLike[str] | Iterable[str | bytes | Mapping[str, object]],
    *,
    strict: bool = False,
) -> Iterator[Record]:
    """Yield the Records stored in ``source`` (FR-030).

    ``source`` is a path to a file of JSON lines, or any iterable of lines (``str`` or
    ``bytes``) or already-decoded objects — an open file, ``sys.stdin``, the rows of a
    log-store query. Lines that are not obslog records are skipped, because real log
    streams are shared; pass ``strict=True`` to raise ``ValueError`` naming the line
    instead.
    """
    if isinstance(source, (str, os.PathLike)):
        with open(source, encoding="utf-8", errors="replace") as handle:
            yield from _parse(handle, strict, os.fspath(source))
    else:
        yield from _parse(source, strict, "<records>")


def _sequential_ids() -> Callable[[], str]:
    counter = iter(range(1, 10**12))
    return lambda: f"incident-{next(counter):06d}"


def find_incidents(
    records: Iterable[Record],
    *,
    trigger: Level | str | int | Callable[[Record], bool] = Level.ERROR,
    **options: Any,
) -> list[Incident]:
    """Replay ``records`` through a flight recorder and return its incidents (FR-031).

    The same analysis the recorder runs live, applied after the fact: each incident is
    returned once, in its final form, in the order it was first raised. Records of
    different processes (told apart by their resource) are replayed separately, since
    their clocks are unrelated.

    Unlike a live recorder nothing is withheld — there is no storm to survive: by
    default de-duplication and the rate limit are off and the retention limits are
    generous. ``options`` are passed to :class:`FlightRecorder` (``linger``,
    ``max_incident_records``, ``fingerprint``, …). Incident ids are sequential, so the
    same input gives the same output.
    """
    options.setdefault("dedup_interval", 0.0)
    options.setdefault("max_incidents_per_minute", 10**9)
    options.setdefault("max_records", 1_000_000)
    options.setdefault("max_records_per_tree", 100_000)
    options.setdefault("id_generator", _sequential_ids())

    found: dict[str, Incident] = {}

    def collect(incident: Incident) -> None:
        found[incident.incident_id] = incident  # the final delivery replaces the first

    recorders: dict[tuple[object, object], FlightRecorder] = {}
    for record in records:
        resource = record.resource or {}
        process = (resource.get("host.name"), resource.get("process.pid"))
        recorder = recorders.get(process)
        if recorder is None:
            recorder = recorders[process] = FlightRecorder(
                trigger=trigger, on_incident=collect, **options
            )
        recorder.emit(record)
    for recorder in recorders.values():
        recorder.flush()
    return list(found.values())


def summarize(records: Iterable[Record], *, top: int = 10) -> dict[str, Any]:
    """Count what ``records`` contain and list the execution trees that failed (FR-032).

    Returns ``records`` (how many), ``levels`` and ``error_codes`` (counts), ``events``
    (the ``top`` most frequent, as ``[event, count]`` pairs), ``trees`` (how many
    execution trees) and ``failed``: for each tree holding a record at ``ERROR`` or
    above, its ``root``, the ``event``, ``error_code`` and ``timestamp`` of its first
    such record, and how many ``records`` and ``errors`` it has.
    """
    levels: Counter[str] = Counter()
    events: Counter[str] = Counter()
    codes: Counter[str] = Counter()
    sizes: Counter[str | None] = Counter()
    failed: dict[str | None, dict[str, Any]] = {}
    total = 0
    for record in records:
        total += 1
        levels[record.level] += 1
        events[record.event] += 1
        if record.error_code is not None:
            codes[record.error_code] += 1
        tree = record.root_execution or record.execution_id
        sizes[tree] += 1
        if record.severity_number >= _ERROR:
            entry = failed.get(tree)
            if entry is None:
                entry = failed[tree] = {
                    "root": tree,
                    "event": record.event,
                    "error_code": record.error_code,
                    "timestamp": record.timestamp,
                    "errors": 0,
                }
            entry["errors"] += 1
            if entry["error_code"] is None:
                entry["error_code"] = record.error_code
    for tree, entry in failed.items():
        entry["records"] = sizes[tree]
    order = {level.name: int(level) for level in Level}
    return {
        "records": total,
        "levels": dict(sorted(levels.items(), key=lambda item: order.get(item[0], 0))),
        "events": [[event, count] for event, count in events.most_common(top)],
        "error_codes": dict(codes.most_common()),
        "trees": sum(1 for tree in sizes if tree is not None),
        "failed": list(failed.values()),
    }
