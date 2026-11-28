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
fields; PRIN-002) and never calls a model (PRIN-008). Memory is bounded both in records
and in bytes (DIAG-016), incident production is coalesced and rate limited, and any
evidence dropped by those limits is counted and reported rather than lost silently
(DIAG-012).

Handlers run on the emitting thread by default, which is what makes the first delivery
durable and keeps the recorder free of threads. ``delivery="background"`` moves them to
one daemon thread instead (DIAG-017): no application thread waits for a handler, and an
incident whose window has passed is delivered on time even when the application has
gone quiet.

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
from obslog.core import forksafe
from obslog.core.ids import default_id_generator
from obslog.core.notices import Notices
from obslog.core.record import Record
from obslog.diagnostics.baseline import Baselines, Sketch, root_operation
from obslog.diagnostics.incident import Incident, is_completion
from obslog.diagnostics.watch import notify

#: Guard against malformed (cyclic or absurdly deep) parent links.
_MAX_DEPTH = 64
#: Upper bound on distinct fingerprints tracked for de-duplication.
_MAX_FINGERPRINTS = 1024
_MINUTE_NS = 60 * 1_000_000_000
_SECOND_NS = 1_000_000_000
_ERROR = int(Level.ERROR)
_SEQ = attrgetter("seq")
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_-]")
#: Default bound on the estimated bytes of retained records (DIAG-016).
_DEFAULT_MAX_BYTES = 32 * 1024 * 1024
#: Stands in for "no limit" so the hot path compares integers either way.
_UNBOUNDED = 1 << 62
_DELIVERIES = ("inline", "background")
#: Incidents waiting for the background thread; beyond this they are counted and dropped.
_MAX_PENDING = 256
#: Seconds ``flush()``/``close()`` wait for a delivery already running on that thread.
_DRAIN_TIMEOUT = 5.0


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


class _Entry:
    """One retained record, its emission order, size, and whether it was shipped."""

    __slots__ = ("delivered", "record", "seq", "size")

    def __init__(self, record: Record, seq: int, size: int) -> None:
        self.record = record
        self.seq = seq
        #: Estimated bytes held by the record; 0 when bytes are not being counted.
        self.size = size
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
        "root",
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
        root: str | None,
    ) -> None:
        self.incident_id = incident_id
        #: Key of the execution tree, for the root operation's baseline.
        self.root = root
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

    __slots__ = ("bytes", "entries", "hot_until", "open", "truncated")

    def __init__(self) -> None:
        self.entries: deque[_Entry] = deque()
        #: Estimated bytes of ``entries``.
        self.bytes = 0
        #: Monotonic deadline until which this tree is verbose and raises no incident.
        self.hot_until = 0
        #: The incident this tree is currently collecting for, if any.
        self.open: _Open | None = None
        #: Records of this tree dropped by a per-tree limit.
        self.truncated = 0


class _Mailbox:
    """What the recorder and its background delivery thread share (DIAG-017)."""

    __slots__ = ("busy", "cond", "pending", "stopped", "wake_at")

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.pending: deque[Incident] = deque()
        #: The thread is delivering a batch it has already taken out of ``pending``.
        self.busy = False
        self.stopped = False
        #: Monotonic time of the earliest window still open, for the thread to wake at.
        self.wake_at: int | None = None


def _stop(mailbox: _Mailbox) -> None:
    with mailbox.cond:
        mailbox.stopped = True
        mailbox.cond.notify_all()


def _courier(reference: weakref.ReferenceType[FlightRecorder], mailbox: _Mailbox) -> None:
    """Deliver queued incidents, and settle windows that pass while nothing is emitted.

    Holds the recorder only while it works, so an abandoned recorder can be collected;
    its finalizer then stops this thread.
    """
    while True:
        with mailbox.cond:
            while not mailbox.pending and not mailbox.stopped:
                wake_at = mailbox.wake_at
                if wake_at is None:
                    mailbox.cond.wait()
                    continue
                remaining = wake_at - time.monotonic_ns()
                if remaining <= 0 or not mailbox.cond.wait(remaining / _SECOND_NS):
                    break  # a window has passed: settle it
            if mailbox.stopped and not mailbox.pending:
                return
            batch = list(mailbox.pending)
            mailbox.pending.clear()
            mailbox.busy = True
        recorder = reference()
        try:
            if recorder is None:
                return
            batch.extend(recorder._settle_overdue(mailbox))
            recorder._deliver(batch)
        finally:
            del recorder
            with mailbox.cond:
                mailbox.busy = False
                mailbox.cond.notify_all()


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
            recorder._drain()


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
            wait for. Handlers may be called from several threads at once; one that
            raises is isolated.
        delivery: Where handlers run. ``"inline"`` (the default): on the thread that
            emitted the record, before the log call returns — the first delivery is
            then durable even if the process dies a moment later. ``"background"``:
            on one daemon thread owned by the recorder, so no application thread
            waits for a handler, and a ``linger`` window that passes while nothing is
            emitted still settles on time. At most 256 incidents wait for that
            thread; beyond that they are counted as ``undelivered`` and dropped.
        max_records: Upper bound on retained records across all execution trees. The
            least recently active trees are evicted first.
        max_bytes: Upper bound on the estimated memory of retained records, in bytes
            (DIAG-016); ``None`` for no bound but ``max_records``. Enforced like
            ``max_records``: least recently active trees go first, and a tree that
            holds more than the bound on its own loses its oldest records. A single
            record larger than the bound is still retained, alone. The estimate counts
            the text and containers a record carries, not the objects it refers to.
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
        baseline: Learn what successful executions of each root operation have in
            common, and say in each incident how the failing one differs (DIAG-019).
        baseline_interval: Seconds between two successful executions of one operation
            that are learned from; the rest cost nothing.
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
        delivery: str = "inline",
        max_records: int = 10_000,
        max_bytes: int | None = _DEFAULT_MAX_BYTES,
        max_records_per_tree: int | None = None,
        max_incident_records: int = 500,
        linger: float = 10.0,
        dedup_interval: float = 60.0,
        max_incidents_per_minute: int = 30,
        fingerprint: Callable[[Record], str] | None = None,
        id_generator: IdGenerator | None = None,
        baseline: bool = True,
        baseline_interval: float = 1.0,
    ) -> None:
        if delivery not in _DELIVERIES:
            raise ValueError(f"delivery must be one of {list(_DELIVERIES)}, got {delivery!r}")
        if max_records < 1:
            raise ValueError(f"max_records must be >= 1, got {max_records}")
        if max_bytes is not None and max_bytes < 1:
            raise ValueError(f"max_bytes must be >= 1 or None, got {max_bytes}")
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

        self._background = delivery == "background"
        self._max_records = max_records
        self._weigh = max_bytes is not None
        self._max_bytes = max_bytes if max_bytes is not None else _UNBOUNDED
        self._per_tree = min(max_records_per_tree, max_records)
        self._max_incident_records = max_incident_records
        self._linger_ns = _seconds_to_ns("linger", linger)
        self._dedup_ns = _seconds_to_ns("dedup_interval", dedup_interval)
        self._max_per_minute = max_incidents_per_minute
        self._learn = baseline
        self._baseline_ns = _seconds_to_ns("baseline_interval", baseline_interval)
        self._fingerprint = fingerprint if fingerprint is not None else _default_fingerprint
        self._idgen: IdGenerator = (
            id_generator if id_generator is not None else default_id_generator
        )

        self._notices = Notices()
        self._counters = {
            "forwarded": 0,
            "released": 0,
            "triggers": 0,
            "incidents": 0,
            "coalesced": 0,
            "suppressed": 0,
            "dropped": 0,
            "handler_errors": 0,
            "undelivered": 0,
        }
        self._start_over()
        forksafe.track(self)
        # Settle what is still open at interpreter exit, without keeping self alive.
        atexit.register(_settle_at_exit, weakref.ref(self))

    def _start_over(self) -> None:
        """(Re)create the mutable state: at construction, and in a forked child."""
        self._lock = threading.Lock()
        self._local = threading.local()
        # Execution-tree key -> retained records; least recently active tree first.
        self._groups: OrderedDict[str | None, _Group] = OrderedDict()
        self._total = 0
        self._bytes = 0
        self._seq = 0
        # Incidents still collecting, earliest deadline first.
        self._open: deque[_Open] = deque()
        # fingerprint -> [quiet until (monotonic ns), incidents suppressed since the last]
        self._fingerprints: OrderedDict[str, list[int]] = OrderedDict()
        self._window_start = 0
        self._window_count = 0
        # What successful executions look like, per root operation (DIAG-019).
        self._baselines = Baselines(self._baseline_ns) if self._learn else None
        # Background delivery (DIAG-017): created on the first incident.
        self._mailbox: _Mailbox | None = None
        self._courier: threading.Thread | None = None

    # -- Sink protocol -----------------------------------------------------

    def emit(self, record: Record) -> None:
        """Retain ``record``; forward, release and raise an incident as configured."""
        now = record.timestamp_monotonic_ns
        if now is None:
            now = time.monotonic_ns()
        # A handler that logs must not re-trigger the recorder it is running inside.
        triggered = self._is_trigger(record) and not getattr(self._local, "delivering", False)
        fingerprint = self._fingerprint_of(record) if triggered and self._handlers else ""
        # Pure, so it is worked out before taking the lock (DIAG-016).
        size = record._approx_bytes() if self._weigh else 0

        sink = self._sink
        single: Record | None = None
        backlog: list[Record] | None = None
        learn_from: list[Record] | None = None
        raised: str | None = None
        incidents: list[Incident] = []
        with self._lock:
            counters = self._counters
            if self._open and self._open[0].deadline <= now:
                self._settle_due(now, incidents)
            self._seq += 1
            entry = _Entry(record, self._seq, size)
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
                            raised = opened.incident_id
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

            baselines = self._baselines
            if (
                baselines is not None
                and record.execution_id == key
                and record.severity_number < _ERROR
                and group.hot_until == 0
                and is_completion(record)
                and baselines.due(record.event, now)
            ):
                # A root that succeeded and never triggered: a sample of what works.
                learn_from = [item.record for item in group.entries]

            if self._background and incidents:
                # Hand over under the lock, so the courier sees the deliveries of one
                # incident in the order they were made.
                self._post(incidents)
                incidents = []

        if learn_from is not None and baselines is not None:
            baselines.learn(record.event, learn_from, now)
        if raised is not None:
            notify(raised)  # on the emitting thread, so in the unit of work's context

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
        """Deliver every open and queued incident, then flush the downstream sink.

        Open incidents are settled and delivered on the calling thread, so the evidence
        is out when this returns; with ``delivery="background"`` it also waits, for a
        few seconds at most, for a delivery that thread has already started. Retained
        records are *not* released: only a trigger does that.
        """
        self._drain()
        flush = getattr(self._sink, "flush", None)
        if callable(flush):
            flush()

    def close(self) -> None:
        """Flush as :meth:`flush` does, stop the delivery thread, close the sink.

        The recorder stays usable: a later incident starts a new delivery thread.
        """
        self._drain()
        with self._lock:
            mailbox, courier = self._mailbox, self._courier
            self._mailbox = self._courier = None
        if mailbox is not None:
            _stop(mailbox)
        if courier is not None and courier is not threading.current_thread():
            courier.join(timeout=_DRAIN_TIMEOUT)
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

        ``buffered``, ``bytes`` (their estimated memory; 0 without ``max_bytes``),
        ``trees``, ``open`` (incidents still collecting) and ``pending`` (incidents
        waiting for the delivery thread) are current gauges; the rest are totals:
        ``forwarded`` (shipped as emitted), ``released`` (shipped late because of a
        trigger), ``triggers``, ``incidents``, ``coalesced`` (triggers folded into an
        open incident), ``suppressed`` (incidents withheld by de-duplication or the
        rate limit), ``dropped`` (retained records lost to a memory limit),
        ``handler_errors`` and ``undelivered`` (deliveries lost because the delivery
        thread's queue was full).
        """
        with self._lock:
            mailbox = self._mailbox
            return {
                "buffered": self._total,
                "bytes": self._bytes,
                "trees": len(self._groups),
                "open": sum(not collecting.done for collecting in self._open),
                "pending": len(mailbox.pending) if mailbox is not None else 0,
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
            self._notice("trigger", exc)
            return False

    def _fingerprint_of(self, record: Record) -> str:
        try:
            return str(self._fingerprint(record))
        except Exception as exc:
            self._notice("fingerprint", exc)
            return _default_fingerprint(record)

    def _notice(self, what: str, exc: Exception) -> None:
        # Failure isolation: recorder problems never reach the call site (NFR-MAINT-004),
        # and one that repeats on every record does not flood stderr either.
        self._notices(what, f"flight recorder {what} failed: {type(exc).__name__}: {exc}")

    # -- retention (all called with the lock held) --------------------------

    def _retain(self, key: str | None, entry: _Entry) -> _Group:
        groups = self._groups
        group = groups.get(key)
        if group is None:
            group = groups[key] = _Group()
        else:
            groups.move_to_end(key)
        entries = group.entries
        entries.append(entry)
        group.bytes += entry.size
        self._total += 1
        self._bytes += entry.size
        # A tree that is over a limit on its own loses its oldest records; the newest
        # one, just added, always stays.
        while len(entries) > 1 and (len(entries) > self._per_tree or group.bytes > self._max_bytes):
            oldest = entries.popleft()
            group.bytes -= oldest.size
            group.truncated += 1
            self._total -= 1
            self._bytes -= oldest.size
            self._counters["dropped"] += 1
        while (self._total > self._max_records or self._bytes > self._max_bytes) and len(
            groups
        ) > 1:
            # The active tree is last and now fits within the limits on its own, so
            # this only ever evicts other, less recently active trees.
            _, stale = groups.popitem(last=False)
            self._total -= len(stale.entries)
            self._bytes -= stale.bytes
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
        # Records are timestamped before the lock is taken, so a trigger can arrive with
        # a time a little older than the last one: a zero interval must never suppress.
        if (self._dedup_ns and state[0] > now) or not self._within_rate(now):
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
                root=key,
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
            baseline=self._baseline_for(opening, key),
        )

    def _baseline_for(self, records: tuple[Record, ...], root: str | None) -> Sketch | None:
        baselines = self._baselines
        if baselines is None:
            return None
        return baselines.get(root_operation(records, root))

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
        records = collecting.opening + tuple(collecting.aftermath)
        incident = Incident(
            incident_id=collecting.incident_id,
            fingerprint=collecting.fingerprint,
            records=records,
            trigger_index=len(collecting.opening) - 1,
            suppressed=collecting.suppressed,
            truncated=collecting.truncated + collecting.overflow,
            final=True,
            baseline=self._baseline_for(records, collecting.root),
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
                        self._notice(f"incident handler {type(handler).__name__}", exc)
        finally:
            self._local.delivering = False

    # -- background delivery (DIAG-017) --------------------------------------

    def _post(self, incidents: list[Incident]) -> None:
        """Queue ``incidents`` for the delivery thread, starting it if needed (lock held)."""
        mailbox, courier = self._mailbox, self._courier
        if mailbox is None or courier is None or not courier.is_alive():
            carried = mailbox.pending if mailbox is not None else ()
            mailbox = self._mailbox = _Mailbox()
            mailbox.pending.extend(carried)
            courier = self._courier = threading.Thread(
                target=_courier,
                args=(weakref.ref(self), mailbox),
                name="obslog-incidents",
                daemon=True,
            )
            # Stop the thread once nothing else refers to this recorder.
            weakref.finalize(self, _stop, mailbox)
            courier.start()
        with mailbox.cond:
            pending = mailbox.pending
            for incident in incidents:
                if len(pending) < _MAX_PENDING:
                    pending.append(incident)
                else:
                    self._counters["undelivered"] += 1
            mailbox.wake_at = self._open[0].deadline if self._open else None
            mailbox.cond.notify_all()

    def _settle_overdue(self, mailbox: _Mailbox) -> list[Incident]:
        """Settle the windows that passed while nothing was emitted (delivery thread)."""
        settled: list[Incident] = []
        with self._lock:
            now = time.monotonic_ns()
            if self._open and self._open[0].deadline <= now:
                self._settle_due(now, settled)
            with mailbox.cond:
                mailbox.wake_at = self._open[0].deadline if self._open else None
        return settled

    def _drain(self) -> None:
        """Settle every open incident and get every incident delivered (flush/close/exit).

        With a live delivery thread the settled incidents join its queue — one thread
        delivering keeps the deliveries of each incident in order — and this waits for
        the queue to empty, for ``_DRAIN_TIMEOUT`` at most. Otherwise, or when called
        from a handler on that thread, everything is delivered here.
        """
        current = threading.current_thread()
        with self._lock:
            settled = [self._settle(collecting) for collecting in self._open if not collecting.done]
            self._open.clear()
            mailbox, courier = self._mailbox, self._courier
            relay = mailbox is not None and courier is not None and courier.is_alive()
            if relay and courier is not current:
                if settled:
                    self._post(settled)
                settled = []
            elif mailbox is not None:
                with mailbox.cond:
                    settled[:0] = mailbox.pending  # queued deliveries go first
                    mailbox.pending.clear()
                    mailbox.wake_at = None
                mailbox = None
            else:
                mailbox = None
        self._deliver(settled)
        if mailbox is None:
            return
        deadline = time.monotonic() + _DRAIN_TIMEOUT
        with mailbox.cond:
            while mailbox.pending or mailbox.busy:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or mailbox.stopped:
                    break
                mailbox.cond.wait(remaining)

    # -- fork safety -------------------------------------------------------

    def _after_fork(self) -> None:
        """Start clean in a forked child: fresh locks, no parent records, no thread.

        The parent's open incidents stay the parent's to deliver; delivering them from
        the child too would duplicate them.
        """
        self._start_over()
        self._notices._after_fork()


class IncidentDirectory:
    """An incident handler that writes each incident document to its own JSON file.

    The file is named after the incident id, so the final delivery of an incident
    replaces its first one. Files are written atomically (a reader never sees a partial
    document) and the directory is bounded: once it holds more than ``max_files``
    incidents the oldest are removed. Suited to hosts with no log backend at all — edge
    devices, on-premise appliances, batch jobs, CI — and as the pickup point for an
    external agent.

    Writing costs one file and a rename: the directory is listed on first use and then
    every 32 writes, and between listings the bound is kept from what this handler
    wrote. Several processes may share one directory (each worker of a pre-fork server,
    say); each prunes what it sees, so the directory stays within ``max_files`` plus
    the few written since the last listing.

    Args:
        path: Directory to write into; created on first use.
        max_files: Upper bound on retained incident files.
        indent: JSON indentation; ``None`` writes one compact line.
        fsync: Also force each document to the storage device before it is renamed
            into place, so that it survives a power loss and not just the death of the
            process. Costs a disk round trip per delivery.
        key: Seal each document with an HMAC-SHA256 made with this key instead of a
            plain digest (DIAG-020), so that whoever holds the key can verify it came,
            unchanged, from this handler (``python -m obslog verify``).
        key_id: Names the key in each document, for whoever verifies it.
    """

    #: Writes between two listings of the directory.
    _RESCAN = 32

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_files: int = 200,
        indent: int | None = None,
        fsync: bool = False,
        key: bytes | None = None,
        key_id: str | None = None,
    ) -> None:
        if max_files < 1:
            raise ValueError(f"max_files must be >= 1, got {max_files}")
        self._path = Path(path)
        self._max_files = max_files
        self._indent = indent
        self._fsync = fsync
        self._key = key
        self._key_id = key_id
        self._lock = threading.Lock()
        # File names, oldest first, as of the last listing plus what was written since.
        self._index: OrderedDict[str, None] = OrderedDict()
        self._since_listing = self._RESCAN  # list on first use
        forksafe.track(self)

    @property
    def path(self) -> Path:
        """The directory incidents are written to."""
        return self._path

    def __call__(self, incident: Incident) -> None:
        payload = incident.to_json(indent=self._indent, key=self._key, key_id=self._key_id).encode(
            "utf-8"
        )
        # Never let an incident id choose where the file goes.
        name = _UNSAFE_NAME.sub("_", incident.incident_id) or "incident"
        filename = f"{name}.json"
        with self._lock:
            if self._since_listing >= self._RESCAN:
                self._path.mkdir(parents=True, exist_ok=True)
            temporary = self._path / f".{name}.{os.getpid()}.tmp"
            try:
                self._write(temporary, payload)
            except FileNotFoundError:  # the directory was removed since the listing
                self._path.mkdir(parents=True, exist_ok=True)
                self._write(temporary, payload)
            os.replace(temporary, self._path / filename)
            index = self._index
            index[filename] = None
            index.move_to_end(filename)
            self._since_listing += 1
            if self._since_listing >= self._RESCAN:
                self._list()
            self._prune()

    def _write(self, path: Path, payload: bytes) -> None:
        with open(path, "wb") as handle:
            handle.write(payload)
            if self._fsync:
                handle.flush()
                os.fsync(handle.fileno())

    def _list(self) -> None:
        aged: list[tuple[int, str]] = []
        for candidate in self._path.glob("*.json"):
            try:
                aged.append((candidate.stat().st_mtime_ns, candidate.name))
            except OSError:  # pragma: no cover - removed concurrently by another process
                continue
        aged.sort()
        self._index = OrderedDict((name, None) for _, name in aged)
        self._since_listing = 0

    def _prune(self) -> None:
        index = self._index
        while len(index) > self._max_files:
            stale, _ = index.popitem(last=False)
            with contextlib.suppress(OSError):
                (self._path / stale).unlink()

    def _after_fork(self) -> None:
        self._lock = threading.Lock()
        self._since_listing = self._RESCAN  # what the parent wrote next is unknown here
