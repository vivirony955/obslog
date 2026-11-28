"""Evidence drills: fail every scope on purpose, and check the evidence (PRODUCT.md FR-024).

The production checklist ends with "trigger a failure in staging and read the incident".
A drill does that for every ``operation()`` scope of a unit of work, in a test:

1. it runs the unit of work once to learn which scopes it enters;
2. then once per scope, raising :class:`DrillFault` as that scope is entered;
3. and for each, it checks the incident the flight recorder produced: was there one,
   and does it hold the fields you said you would need to explain the failure?

::

    from obslog.testing import drill


    def test_checkout_failures_are_explainable():
        report = drill(lambda: checkout(cart), expect=["order_id", "error_code"])
        report.assert_complete()

A field counts as present when any record of the incident carries it — as a
``metadata`` key, or as a reserved field that is set (``error_code``, ``request_id``,
…). Nothing here interprets values (PRIN-002): it checks that evidence exists, not what
it says.

A drill patches ``Logger.operation`` for its duration and redirects the provider to a
flight recorder of its own; run it where nothing else logs concurrently, as tests do.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable

from obslog.api.levels import Level
from obslog.api.logger import Logger
from obslog.core.record import Record
from obslog.diagnostics.incident import Incident
from obslog.diagnostics.recorder import FlightRecorder

if TYPE_CHECKING:
    from obslog.core.provider import Telemetry

#: Reserved Record fields an ``expect`` entry may name.
_RESERVED = frozenset(
    {
        "component",
        "message",
        "request_id",
        "trace_id",
        "span_id",
        "execution_id",
        "parent_execution",
        "root_execution",
        "operation",
        "phase",
        "duration_ns",
        "error",
        "error_code",
        "tags",
        "hint",
    }
)


class DrillFault(Exception):
    """The exception a drill raises as it enters the scope under test."""


@dataclass(frozen=True)
class DrillResult:
    """What one drill step found: the scope that was failed and its evidence.

    Attributes:
        operation: Name of the scope that was failed.
        occurrence: Its position among the scopes the unit of work enters (from 1).
        detected: Whether an incident captured the fault.
        missing: Expected fields no record of that incident carries.
        incident: The incident, in its final form, or ``None``.
        raised: Name of the exception that left the unit of work, if one did; ``None``
            when the code handled the fault itself.
    """

    operation: str
    occurrence: int
    detected: bool
    missing: tuple[str, ...]
    incident: Incident | None
    raised: str | None

    @property
    def complete(self) -> bool:
        """An incident captured the fault and holds every expected field."""
        return self.detected and not self.missing


@dataclass(frozen=True)
class DrillReport:
    """Every drill step of one unit of work."""

    results: tuple[DrillResult, ...] = field(default_factory=tuple)

    @property
    def coverage(self) -> float:
        """The share of scopes whose failure produced complete evidence (1.0 when none)."""
        if not self.results:
            return 1.0
        return sum(result.complete for result in self.results) / len(self.results)

    def assert_complete(self) -> None:
        """Raise ``AssertionError`` listing every scope whose evidence falls short."""
        short = [result for result in self.results if not result.complete]
        if short:
            raise AssertionError(f"incomplete evidence for {len(short)} scope(s):\n{self}")

    def __str__(self) -> str:
        lines = [f"evidence coverage {self.coverage:.0%} over {len(self.results)} scope(s)"]
        for result in self.results:
            if not result.detected:
                verdict = "NO INCIDENT"
            elif result.missing:
                verdict = "missing " + ", ".join(result.missing)
            else:
                verdict = "ok"
            records = len(result.incident.records) if result.incident is not None else 0
            lines.append(
                f"  #{result.occurrence:<3} {result.operation:<32} {verdict}  (records={records})"
            )
        return "\n".join(lines)


def _carries(record: Record, name: str) -> bool:
    if name in _RESERVED and getattr(record, name, None) is not None:
        return True
    metadata = record.metadata
    return metadata is not None and name in metadata


def _expected(
    expect: Sequence[str] | Mapping[str, Sequence[str]], operation: str
) -> tuple[str, ...]:
    if isinstance(expect, Mapping):
        return tuple(expect.get("*", ())) + tuple(expect.get(operation, ()))
    return tuple(expect)


def _is_fault(record: Record) -> bool:
    error = record.error
    return error is not None and error.get("type") == DrillFault.__name__


@contextmanager
def _instrumented(target: int, entered: list[str]) -> Iterator[None]:
    """Patch ``Logger.operation`` to count scopes, and fail the ``target``-th one."""
    original = Logger.operation

    def operation(self: Logger, name: str, /, **kwargs: Any) -> Any:
        scope = original(self, name, **kwargs)
        entered.append(name)
        if len(entered) != target:
            return scope
        return _failing(scope, name)

    Logger.operation = operation  # type: ignore[method-assign]
    try:
        yield
    finally:
        Logger.operation = original  # type: ignore[method-assign]


@contextmanager
def _failing(scope: Any, name: str) -> Iterator[Any]:
    with scope:
        # Raised inside the scope, so the scope records it as its own failure.
        raise DrillFault(f"drill: injected into {name!r}")
    yield  # pragma: no cover - never reached


def _run(work: Callable[[], object]) -> None:
    result = work()
    if inspect.isawaitable(result):

        async def wait() -> None:
            await result

        asyncio.run(wait())


def drill(
    work: Callable[[], object],
    *,
    expect: Sequence[str] | Mapping[str, Sequence[str]] = (),
    telemetry: Telemetry | None = None,
    level: Level | str | int = Level.TRACE,
) -> DrillReport:
    """Fail each ``operation()`` scope of ``work`` in turn and check the evidence (FR-024).

    Args:
        work: The unit of work, called with no arguments once per scope plus once to
            learn its scopes. It may return an awaitable, which is run to completion.
            It must enter the same scopes, in the same order, each time it runs.
        expect: Fields the incident must carry: a list for every scope, or a mapping
            from scope name to a list (``"*"`` applies to every scope).
        telemetry: The provider ``work`` logs to; the default provider if omitted. It
            is redirected to the drill's recorder while the drill runs, and restored.
        level: The capture level while drilling.

    Returns:
        A :class:`DrillReport` with one result per scope.
    """
    from obslog.core import provider as _provider
    from obslog.core.provider import _coerce_threshold

    target = telemetry if telemetry is not None else _provider._get_default()
    deliveries: dict[str, Incident] = {}

    def collect(incident: Incident) -> None:
        deliveries[incident.incident_id] = incident  # the final delivery replaces the first

    counter = iter(range(1, 10**9))
    recorder = FlightRecorder(
        on_incident=collect,
        linger=3600.0,  # settled by flush(), not by time
        dedup_interval=0.0,
        max_incidents_per_minute=10**9,
        max_bytes=None,
        id_generator=lambda: f"drill-{next(counter)}",
    )
    state = target._snapshot()
    target._swap(threshold=_coerce_threshold(level), sinks=[recorder])
    try:
        scopes: list[str] = []
        with _instrumented(0, scopes):
            _run(work)
        recorder.flush()
        deliveries.clear()

        results = []
        for occurrence, name in enumerate(scopes, 1):
            raised: str | None = None
            with _instrumented(occurrence, []):
                try:
                    _run(work)
                except Exception as exc:
                    raised = type(exc).__name__
            recorder.flush()
            found = [
                incident
                for incident in deliveries.values()
                if any(_is_fault(record) for record in incident.records)
            ]
            deliveries.clear()
            incident = found[0] if found else None
            wanted = _expected(expect, name)
            missing: tuple[str, ...] = ()
            if incident is not None:
                missing = tuple(
                    wanted_field
                    for wanted_field in wanted
                    if not any(_carries(record, wanted_field) for record in incident.records)
                )
            results.append(
                DrillResult(
                    operation=name,
                    occurrence=occurrence,
                    detected=incident is not None,
                    missing=missing if incident is not None else wanted,
                    incident=incident,
                    raised=raised,
                )
            )
        return DrillReport(tuple(results))
    finally:
        target._restore(state)
