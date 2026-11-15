"""Flight recorder: tail-triggered, execution-scoped evidence capture (DIAG-009..014).

Detailed (``DEBUG``/``TRACE``) evidence is what localizes a root cause, and it is exactly
what production systems cannot afford to ship all the time. The flight recorder resolves
that tension: it *retains* every record in bounded memory, grouped by execution tree,
and ships only records at or above a *live* level. When a record satisfies the *trigger*
(``ERROR`` and above by default) the recorder, for that record's whole execution tree:

1. **releases** the retained records downstream, in emission order, ahead of the trigger
   record — so the log stream holds the full detail for executions that failed and only
   the live level for those that did not;
2. keeps the tree **verbose** for a ``linger`` window, so what follows the failure is
   shipped as it happens;
3. hands a single, self-contained :class:`~obslog.diagnostics.incident.Incident` to the
   application's ``on_incident`` handlers, for an external AI agent or a human.

An incident is delivered **twice under one id**: at once, when it triggers, so the
evidence is durable even if the process dies a moment later (``final=False``); and again
when the execution tree has settled, now including what followed the trigger — the
failure propagating outwards, and the application's own error record with its stable
``error_code`` (``final=True``). A tree settles when its root operation completes, else
when the ``linger`` window has passed, else on ``flush()``/``close()`` or interpreter
exit.

An execution tree is identified by ``root_execution`` (or, for the root itself,
``execution_id``), so grouping is exact and costs one dictionary lookup per record.
Records with no execution at all share a single *unscoped* group.

The recorder is an ordinary sink (FR-005): it does not change the ``Sink`` contract. It
performs no I/O of its own, is domain-agnostic (its defaults read only reserved Record
fields; PRIN-002) and never calls a model (PRIN-008). Memory is bounded, incident
production is coalesced and rate limited, and any evidence dropped by those limits is
counted and reported rather than lost silently (DIAG-012).

Because records are retained, the provider level must admit them: set the provider to
the *capture* level and let ``live_level`` decide what is shipped::

    recorder = FlightRecorder(Stream(), on_incident=IncidentDirectory("incidents"))
    obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["password"])])

Processors run in front of the recorder, so retained, released and incident records are
already redacted (NFR-SEC-002).
"""

from __future__ import annotations

import atexit
import contextlib
import os
import re
import sys
import threading
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Iterable
from operator import attrgetter
from pathlib import Path
from typing import Callable

from obslog.api.levels import Level
from obslog.api.protocols import IdGenerator, Sink
from obslog.core.ids import default_id_generator
from obslog.core.record import Record
from obslog.diagnostics.incident import Incident, is_completion

#: Guard against malformed (cyclic or absurdly deep) parent links.
_MAX_DEPTH = 64
#: Upper bound on distinct fingerprints tracked for de-duplication.
_MAX_FINGERPRINTS = 1024
_MINUTE_NS = 60 * 1_000_000_000
_SEQ = attrgetter("seq")
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")


def _threshold(level: Level | str | int) -> int:
    """Coerce a level specifier to a numeric severity threshold."""
    if isinstance(level, int) and not isinstance(level, (bool, Level)):
        return level
    return int(Level.parse(level))


def _seconds_to_ns(name: str, seconds: float) -> int:
    if seconds < 0:
        raise ValueError(f"{name} must be >= 0, got {seconds}")
    return int(seconds * 1_000_000_000)


def _default_fingerprint(record: Record) -> str:
    """Group failures by ``event`` plus ``error_code`` (or, failing that, error type)."""
    detail = record.error_code
    if detail is None and record.error is not None:
        kind = record.error.get("type")
        detail = None if kind is None else str(kind)
    return record.event if detail is None else f"{record.event}:{detail}"


def _notice(what: str, exc: Exception) -> None:
    # Failure isolation: recorder problems never reach the call site (NFR-MAINT-004).
    with contextlib.suppress(Exception):
        print(
            f"[obslog] flight recorder {what} failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


class _Entry:
    """One retained record, its emission order, and whether it was shipped downstream."""

    __slots__ = ("delivered", "record", "seq")

    def __init__(self, record: Record, seq: int) -> None:
        self.record = record
        self.seq = seq
        self.delivered = False


class _Open:
    """An incident that has triggered and is still collecting what follows."""

    __slots__ = (
        "aftermath",
        "deadline",
        "done",
        "fingerprint",
        "incident_id",
        "opening",
        "overflow",
        "room",
        "suppressed",
        "truncated",
    )

    def __init__(
        self,
        incident_id: str,
        fingerprint: str,
        opening: tuple[Record, ...],
        *,
        suppressed: int,
        truncated: int,
        deadline: int,
        room: int,
    ) -> None:
        self.incident_id = incident_id
        self.fingerprint = fingerprint
        #: The evidence as of the trigger; its last record is the trigger itself.
        self.opening = opening
        #: The first ``room`` records that followed the trigger in the same tree.
        self.aftermath: list[Record] = []
        self.room = room
        #: Records that followed but did not fit.
        self.overflow = 0
        self.suppressed = suppressed
        self.truncated = truncated
        self.deadline = deadline
        self.done = False


class _Group:
    """The retained records of one execution tree, oldest first."""

    __slots__ = ("entries", "hot_until", "open", "truncated")

    def __init__(self) -> None:
        self.entries: deque[_Entry] = deque()
        #: Monotonic deadline until which this tree is verbose and raises no incident.
        self.hot_until = 0
        #: The incident this tree is currently collecting for, if any.
        self.open: _Open | None = None
        #: Records of this tree dropped by the per-tree limit.
        self.truncated = 0


def _core_executions(entries: Iterable[_Entry], anchor: str | None) -> set[str | None]:
    """Return the anchor execution, its ancestors and its descendants.

    These are the executions on and under the failing path — the evidence an incident
    keeps first when a tree is larger than the incident budget.
    """
    parents: dict[str, str] = {}
    children: dict[str, list[str]] = {}
    for entry in entries:
        execution_id = entry.record.execution_id
        parent = entry.record.parent_execution
        if execution_id is not None and parent is not None and execution_id not in parents:
            parents[execution_id] = parent
            children.setdefault(parent, []).append(execution_id)

    core: set[str | None] = {anchor}
    current = anchor
    for _ in range(_MAX_DEPTH):  # ancestors
        parent = parents.get(current) if current is not None else None
        if parent is None or parent in core:
            break
        core.add(parent)
        current = parent
    stack = [anchor] if anchor is not None else []
    while stack:  # descendants
        for child in children.get(stack.pop(), ()):
            if child not in core:
                core.add(child)
                stack.append(child)
    return core


def _settle_at_exit(reference: weakref.ReferenceType[FlightRecorder]) -> None:
    recorder = reference()
    if recorder is not None:
        with contextlib.suppress(Exception):
            recorder._deliver(recorder._settle_all())


class FlightRecorder:
    """A sink that retains recent records and releases them when an execution fails.

    Args:
        sink: Downstream sink for the live stream. ``None`` retains records only, for
            use with ``on_incident`` and :meth:`snapshot`.
        live_level: Records at or above this level are forwarded as they are emitted;
            lower records are retained and forwarded only if their execution triggers.
        trigger: A level (a record at or above it triggers) or a predicate
            ``(record) -> bool``, e.g. ``lambda r: (r.duration_ns or 0) > 2_000_000_000``
            to capture slow operations.
        on_incident: One handler, or several, called with each
            :class:`~obslog.diagnostics.incident.Incident`: once when it triggers
            (``final=False``) and once when its tree has settled (``final=True``), with
            the same ``incident_id`` — or just once, final, when there is nothing to
            wait for. Handlers run synchronously on the emitting thread; one that
            raises is isolated.
        max_records: Upper bound on retained records across all execution trees. The
            least recently active trees are evicted first.
        max_records_per_tree: Upper bound for a single execution tree; its oldest
            records are dropped first. Defaults to ``min(max_records, 1000)``.
        max_incident_records: Upper bound on the records in one incident. A quarter is
            held back for the records that follow the trigger. When the tree holds more
            than the rest, the failing execution, its ancestors and its descendants are
            kept first, then the most recent of the others.
        linger: Seconds for which a triggered tree stays verbose, cannot raise a second
            incident (one failure propagating through nested scopes is one incident),
            and keeps collecting for the final delivery. ``0`` disables all three.
        dedup_interval: Minimum seconds between two incidents sharing a fingerprint.
        max_incidents_per_minute: Global ceiling on incidents, whatever their
            fingerprint.
        fingerprint: Grouping key ``(record) -> str`` for ``dedup_interval``. Defaults
            to ``event`` plus ``error_code`` (or the error type).
        id_generator: Source of incident ids (injectable for deterministic tests).
    """

    def __init__(
        self,
        sink: Sink | None = None,
        *,
        live_level: Level | str | int = Level.INFO,
        trigger: Level | str | int | Callable[[Record], bool] = Level.ERROR,
        on_incident: Callable[[Incident], None]
        | Iterable[Callable[[Incident], None]]
        | None = None,
        max_records: int = 10_000,
        max_records_per_tree: int | None = None,
        max_incident_records: int = 500,
        linger: float = 10.0,
        dedup_interval: float = 60.0,
        max_incidents_per_minute: int = 30,
        fingerprint: Callable[[Record], str] | None = None,
        id_generator: IdGenerator | None = None,
    ) -> None:
        if max_records < 1:
            raise ValueError(f"max_records must be >= 1, got {max_records}")
        if max_records_per_tree is None:
            max_records_per_tree = min(max_records, 1000)
        if max_records_per_tree < 1:
            raise ValueError(f"max_records_per_tree must be >= 1, got {max_records_per_tree}")
        if max_incident_records < 1:
            raise ValueError(f"max_incident_records must be >= 1, got {max_incident_records}")
        if max_incidents_per_minute < 1:
            raise ValueError(
                f"max_incidents_per_minute must be >= 1, got {max_incidents_per_minute}"
            )

        self._sink = sink
        self._live_threshold = _threshold(live_level)
        self._predicate: Callable[[Record], bool] | None = None
        self._trigger_threshold = 0
        if callable(trigger):
            self._predicate = trigger
        else:
            self._trigger_threshold = _threshold(trigger)

        if on_incident is None:
            self._handlers: tuple[Callable[[Incident], None], ...] = ()
        elif callable(on_incident):
            self._handlers = (on_incident,)
        else:
            self._handlers = tuple(on_incident)

        self._max_records = max_records
        self._per_tree = min(max_records_per_tree, max_records)
        self._max_incident_records = max_incident_records
        self._linger_ns = _seconds_to_ns("linger", linger)
        self._dedup_ns = _seconds_to_ns("dedup_interval", dedup_interval)
        self._max_per_minute = max_incidents_per_minute
        self._fingerprint = fingerprint if fingerprint is not None else _default_fingerprint
        self._idgen: IdGenerator = (
            id_generator if id_generator is not None else default_id_generator
        )

        self._lock = threading.Lock()
        self._local = threading.local()
        # Execution-tree key -> retained records; least recently active tree first.
        self._groups: OrderedDict[str | None, _Group] = OrderedDict()
        self._total = 0
        self._seq = 0
        # Incidents still collecting, earliest deadline first.
        self._open: deque[_Open] = deque()
        # fingerprint -> [quiet until (monotonic ns), incidents suppressed since the last]
        self._fingerprints: OrderedDict[str, list[int]] = OrderedDict()
        self._window_start = 0
        self._window_count = 0
        self._counters = {
            "forwarded": 0,
            "released": 0,
            "triggers": 0,
            "incidents": 0,
            "coalesced": 0,
            "suppressed": 0,
            "dropped": 0,
            "handler_errors": 0,
        }
        self._register_fork_handler()
        # Settle what is still open at interpreter exit, without keeping self alive.
        atexit.register(_settle_at_exit, weakref.ref(self))

    # -- Sink protocol -----------------------------------------------------

    def emit(self, record: Record) -> None:
        """Retain ``record``; forward, release and raise an incident as configured."""
        now = record.timestamp_monotonic_ns
        if now is None:
            now = time.monotonic_ns()
        # A handler that logs must not re-trigger the recorder it is running inside.
        triggered = self._is_trigger(record) and not getattr(self._local, "delivering", False)
        fingerprint = self._fingerprint_of(record) if triggered and self._handlers else ""

        sink = self._sink
        single: Record | None = None
        backlog: list[Record] | None = None
        incidents: list[Incident] = []
        with self._lock:
            counters = self._counters
            if self._open and self._open[0].deadline <= now:
                self._settle_due(now, incidents)
            self._seq += 1
            entry = _Entry(record, self._seq)
            key = record.root_execution or record.execution_id
            group = self._retain(key, entry)
            hot = group.hot_until > now

            collecting = group.open
            if collecting is not None:
                if collecting.done:
                    group.open = None
                else:
                    if len(collecting.aftermath) < collecting.room:
                        collecting.aftermath.append(record)
                    else:
                        collecting.overflow += 1
                    if record.execution_id == key and is_completion(record):
                        # The root scope has finished: the incident is complete.
                        incidents.append(self._settle(collecting))
                        group.open = None

            if triggered:
                counters["triggers"] += 1
                if hot:
                    # One failure propagating through nested scopes is one incident.
                    counters["coalesced"] += 1
                else:
                    group.hot_until = now + self._linger_ns
                    if self._handlers:
                        opened = self._open_incident(record, key, group, fingerprint, now)
                        if opened is not None:
                            incidents.append(opened)
                if sink is not None:
                    if hot:
                        entry.delivered = True
                        single = record
                    else:
                        backlog = self._release(group)
                    counters["forwarded"] += 1
            elif sink is not None and (hot or record.severity_number >= self._live_threshold):
                entry.delivered = True
                counters["forwarded"] += 1
                single = record

        try:
            if sink is not None:
                if backlog is not None:
                    for retained in backlog:
                        sink.emit(retained)
                elif single is not None:
                    sink.emit(single)
        finally:
            # Evidence capture must not depend on the health of the live path.
            if incidents:
                self._deliver(incidents)

    def flush(self) -> None:
        """Settle every open incident, then flush the downstream sink.

        Retained records are *not* released: only a trigger does that.
        """
        self._deliver(self._settle_all())
        flush = getattr(self._sink, "flush", None)
        if callable(flush):
            flush()

    def close(self) -> None:
        """Settle every open incident, then close the downstream sink if it can be."""
        self._deliver(self._settle_all())
        close = getattr(self._sink, "close", None)
        if callable(close):
            close()

    # -- on-demand evidence ------------------------------------------------

    def snapshot(
        self, execution_id: str | None = None, *, reason: str = "manual"
    ) -> Incident | None:
        """Return retained evidence as an incident, without waiting for a trigger.

        With ``execution_id`` (the id of a tree's root, or of any execution that has
        emitted within it) the incident covers that execution tree; without it, the
        most recent retained records of every tree. Returns ``None`` when nothing
        matches. The incident is returned, not delivered: pass it to a handler or
        serialize it yourself — from ``sys.excepthook``, a signal handler, a health
        endpoint, or a "report a problem" action. ``reason`` becomes its fingerprint.
        """
        with self._lock:
            if execution_id is None:
                entries = [entry for group in self._groups.values() for entry in group.entries]
                entries.sort(key=_SEQ)  # interleave the trees back into emission order
                truncated = sum(group.truncated for group in self._groups.values())
                chosen = entries[-self._max_incident_records :]
            else:
                group = self._find(execution_id)
                if group is None:
                    return None
                entries = list(group.entries)
                truncated = group.truncated
                chosen = self._select(entries, execution_id, self._max_incident_records)
            if not chosen:
                return None
            return Incident(
                incident_id=self._idgen(),
                fingerprint=reason,
                records=tuple(entry.record for entry in chosen),
                trigger_index=None,
                truncated=truncated + len(entries) - len(chosen),
            )

    def stats(self) -> dict[str, int]:
        """Return counters describing what the recorder has done (self-observability).

        ``buffered``, ``trees`` and ``open`` (incidents still collecting) are current
        gauges; the rest are totals: ``forwarded`` (shipped as emitted), ``released``
        (shipped late because of a trigger), ``triggers``, ``incidents``, ``coalesced``
        (triggers folded into an open incident), ``suppressed`` (incidents withheld by
        de-duplication or the rate limit), ``dropped`` (retained records lost to a
        memory limit) and ``handler_errors``.
        """
        with self._lock:
            return {
                "buffered": self._total,
                "trees": len(self._groups),
                "open": sum(not collecting.done for collecting in self._open),
                **self._counters,
            }

    # -- trigger and fingerprint (application callables, run outside the lock) ---

    def _is_trigger(self, record: Record) -> bool:
        predicate = self._predicate
        if predicate is None:
            return record.severity_number >= self._trigger_threshold
        try:
            return bool(predicate(record))
        except Exception as exc:
            _notice("trigger", exc)
            return False

    def _fingerprint_of(self, record: Record) -> str:
        try:
            return str(self._fingerprint(record))
        except Exception as exc:
            _notice("fingerprint", exc)
            return _default_fingerprint(record)

    # -- retention (all called with the lock held) --------------------------

    def _retain(self, key: str | None, entry: _Entry) -> _Group:
        groups = self._groups
        group = groups.get(key)
        if group is None:
            group = groups[key] = _Group()
        else:
            groups.move_to_end(key)
        group.entries.append(entry)
        self._total += 1
        if len(group.entries) > self._per_tree:
            group.entries.popleft()
            group.truncated += 1
            self._total -= 1
            self._counters["dropped"] += 1
        while self._total > self._max_records:
            # The active tree is last and fits within the limit on its own, so this
            # only ever evicts other, less recently active trees.
            _, stale = groups.popitem(last=False)
            self._total -= len(stale.entries)
            self._counters["dropped"] += len(stale.entries)
        return group

    def _find(self, execution_id: str) -> _Group | None:
        group = self._groups.get(execution_id)
        if group is not None:
            return group
        for candidate in self._groups.values():
            if any(entry.record.execution_id == execution_id for entry in candidate.entries):
                return candidate
        return None

    def _release(self, group: _Group) -> list[Record]:
        """Mark the tree's unshipped records shipped and return them in emission order."""
        pending = [entry for entry in group.entries if not entry.delivered]
        for entry in pending:
            entry.delivered = True
        # The trigger record itself is the last one and is not a late release.
        self._counters["released"] += len(pending) - 1
        return [entry.record for entry in pending]

    @staticmethod
    def _select(entries: list[_Entry], anchor: str | None, budget: int) -> list[_Entry]:
        """Choose at most ``budget`` entries, preserving their order."""
        if len(entries) <= budget:
            return entries
        core = _core_executions(entries, anchor)
        keep = [False] * len(entries)
        remaining = budget
        for wanted in (True, False):  # the failing path first, then the rest; newest first
            for index in range(len(entries) - 1, -1, -1):
                if remaining == 0:
                    break
                if not keep[index] and (entries[index].record.execution_id in core) is wanted:
                    keep[index] = True
                    remaining -= 1
        return [entry for index, entry in enumerate(entries) if keep[index]]

    # -- incidents ---------------------------------------------------------

    def _open_incident(
        self, record: Record, key: str | None, group: _Group, fingerprint: str, now: int
    ) -> Incident | None:
        fingerprints = self._fingerprints
        state = fingerprints.get(fingerprint)
        if state is None:
            state = fingerprints[fingerprint] = [0, 0]
            while len(fingerprints) > _MAX_FINGERPRINTS:
                fingerprints.popitem(last=False)
        else:
            fingerprints.move_to_end(fingerprint)
        if state[0] > now or not self._within_rate(now):
            state[1] += 1
            self._counters["suppressed"] += 1
            return None
        suppressed = state[1]
        state[0] = now + self._dedup_ns
        state[1] = 0

        # Nothing can follow when there is no window, or when the trigger is itself the
        # completion of the root scope; otherwise hold part of the budget for what does.
        collects = self._linger_ns > 0 and not (
            record.execution_id == key and is_completion(record)
        )
        limit = self._max_incident_records
        entries = list(group.entries)
        chosen = self._select(
            entries, record.execution_id, limit - limit // 4 if collects else limit
        )
        # The trigger is the newest record of its tree, so it is always chosen last.
        opening = tuple(item.record for item in chosen)
        truncated = group.truncated + len(entries) - len(chosen)
        incident_id = self._idgen()
        self._counters["incidents"] += 1
        if collects:
            group.open = collecting = _Open(
                incident_id,
                fingerprint,
                opening,
                suppressed=suppressed,
                truncated=truncated,
                deadline=now + self._linger_ns,
                room=limit - len(opening),
            )
            self._open.append(collecting)
        return Incident(
            incident_id=incident_id,
            fingerprint=fingerprint,
            records=opening,
            trigger_index=len(opening) - 1,
            suppressed=suppressed,
            truncated=truncated,
            final=not collects,
        )

    def _within_rate(self, now: int) -> bool:
        if now - self._window_start >= _MINUTE_NS:
            self._window_start = now
            self._window_count = 0
        if self._window_count >= self._max_per_minute:
            return False
        self._window_count += 1
        return True

    def _settle(self, collecting: _Open) -> Incident:
        """Close a collecting incident and return its final form."""
        collecting.done = True
        incident = Incident(
            incident_id=collecting.incident_id,
            fingerprint=collecting.fingerprint,
            records=collecting.opening + tuple(collecting.aftermath),
            trigger_index=len(collecting.opening) - 1,
            suppressed=collecting.suppressed,
            truncated=collecting.truncated + collecting.overflow,
            final=True,
        )
        collecting.opening = ()  # release the records now, not when the deadline passes
        collecting.aftermath = []
        return incident

    def _settle_due(self, now: int, out: list[Incident]) -> None:
        opened = self._open
        while opened and opened[0].deadline <= now:
            collecting = opened.popleft()
            if not collecting.done:
                out.append(self._settle(collecting))

    def _settle_all(self) -> list[Incident]:
        with self._lock:
            settled = [self._settle(collecting) for collecting in self._open if not collecting.done]
            self._open.clear()
            return settled

    def _deliver(self, incidents: list[Incident]) -> None:
        if not incidents:
            return
        self._local.delivering = True
        try:
            for incident in incidents:
                for handler in self._handlers:
                    try:
                        handler(incident)
                    except Exception as exc:
                        with self._lock:
                            self._counters["handler_errors"] += 1
                        _notice(f"incident handler {type(handler).__name__}", exc)
        finally:
            self._local.delivering = False

    # -- fork safety -------------------------------------------------------

    def _register_fork_handler(self) -> None:
        register = getattr(os, "register_at_fork", None)
        if register is None:  # pragma: no cover - platforms without fork (Windows)
            return
        reference = weakref.ref(self)

        def _after_fork_in_child() -> None:  # pragma: no cover - exercised only on fork
            recorder = reference()
            if recorder is not None:
                recorder._reset_after_fork()

        register(after_in_child=_after_fork_in_child)

    def _reset_after_fork(self) -> None:
        """Start clean in a forked child: a fresh lock and none of the parent's records."""
        self._lock = threading.Lock()
        self._local = threading.local()
        self._groups.clear()
        self._open.clear()
        self._fingerprints.clear()
        self._total = 0


class IncidentDirectory:
    """An incident handler that writes each incident document to its own JSON file.

    The file is named after the incident id, so the final delivery of an incident
    replaces its first one. Files are written atomically (a reader never sees a partial
    document) and the directory is bounded: once it holds more than ``max_files``
    incidents the oldest are removed. Suited to hosts with no log backend at all — edge
    devices, on-premise appliances, batch jobs, CI — and as the pickup point for an
    external agent.

    Args:
        path: Directory to write into; created on first use.
        max_files: Upper bound on retained incident files.
        indent: JSON indentation; ``None`` writes one compact line.
    """

    def __init__(
        self, path: str | os.PathLike[str], *, max_files: int = 200, indent: int | None = None
    ) -> None:
        if max_files < 1:
            raise ValueError(f"max_files must be >= 1, got {max_files}")
        self._path = Path(path)
        self._max_files = max_files
        self._indent = indent
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        """The directory incidents are written to."""
        return self._path

    def __call__(self, incident: Incident) -> None:
        payload = incident.to_json(indent=self._indent).encode("utf-8")
        # Never let an incident id choose where the file goes.
        name = _UNSAFE_NAME.sub("_", incident.incident_id) or "incident"
        with self._lock:
            self._path.mkdir(parents=True, exist_ok=True)
            temporary = self._path / f".{name}.json.tmp"
            temporary.write_bytes(payload)
            os.replace(temporary, self._path / f"{name}.json")
            self._prune()

    def _prune(self) -> None:
        aged: list[tuple[int, str, Path]] = []
        for candidate in self._path.glob("*.json"):
            try:
                aged.append((candidate.stat().st_mtime_ns, candidate.name, candidate))
            except OSError:  # pragma: no cover - removed concurrently by another process
                continue
        aged.sort()
        for _, _, stale in aged[: max(0, len(aged) - self._max_files)]:
            with contextlib.suppress(OSError):
                stale.unlink()
