"""Last-good baselines: how a failing execution differs from the ones that worked (DIAG-019).

An incident shows what a failing execution did. Whoever reads it — an agent, a person —
then has to know what *normal* looks like to spot what is off, and a log does not say.
The flight recorder knows: it has just watched the same operation succeed. So it keeps,
per root operation name, a compact sketch of its recent successful executions:

- the **steps**: the events they emitted, in order of first appearance;
- the **values**: for each step, the scalar fields it carried, and whether each value
  was the *same* in every sampled successful execution (a value that varies — an id, a
  counter, a timestamp — is marked volatile and never compared again).

An incident then carries a ``baseline`` section: steps the successful executions had and
this one did not reach, steps they never had, and every field whose value was stable
across the successful executions but is different now — with both values and the index
of the record. Nothing here knows what a field means (PRIN-002): it compares event names,
field names and values for equality, nothing else.

Learning is sampled — at most one successful execution per operation per
``interval`` — so its cost does not grow with traffic. The sketch is bounded (steps,
fields per step, value length, operations), and values come from records that
processors have already redacted (NFR-SEC-002).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from obslog.core.record import Record

#: Bounds on one sketch, and on how many operations are remembered.
_MAX_STEPS = 128
_MAX_FIELDS = 32
_MAX_TEXT = 200
_MAX_VALUES = 512
_MAX_OPERATIONS = 256
#: Entries listed per section of an incident's ``baseline``.
_MAX_LISTED = 20
#: A value must have been seen this many times, always the same, to be compared.
_MIN_RUNS = 2

_Key = tuple[str, str]  # (event, field)
_SCALARS = (str, int, float, bool, type(None))


@dataclass(frozen=True)
class _Value:
    value: object
    seen: int
    volatile: bool


@dataclass(frozen=True)
class Sketch:
    """What the sampled successful executions of one root operation had in common."""

    operation: str
    runs: int
    steps: tuple[str, ...]
    values: Mapping[_Key, _Value]

    def compare(self, records: Sequence[Record]) -> dict[str, object]:
        """Return the ``baseline`` section of an incident holding ``records``."""
        failing_steps: dict[str, None] = {}
        failing: dict[_Key, tuple[object, int]] = {}
        for index, record in enumerate(records):
            failing_steps.setdefault(record.event, None)
            for field_name, value in _scalars(record):
                failing.setdefault((record.event, field_name), (value, index))

        changed: list[dict[str, object]] = []
        for key, (value, index) in failing.items():
            known = self.values.get(key)
            if known is None or known.volatile or known.seen < _MIN_RUNS:
                continue
            if _same(known.value, value):
                continue
            changed.append(
                {
                    "event": key[0],
                    "field": key[1],
                    "baseline": known.value,
                    "value": value,
                    "record": index,
                }
            )
        known_steps = set(self.steps)
        return {
            "operation": self.operation,
            "runs": self.runs,
            "changed": changed[:_MAX_LISTED],
            "missing_steps": [s for s in self.steps if s not in failing_steps][:_MAX_LISTED],
            "unexpected_steps": [s for s in failing_steps if s not in known_steps][:_MAX_LISTED],
        }


def _same(left: object, right: object) -> bool:
    # True == 1 in Python; in evidence a boolean and a number are different values.
    return type(left) is type(right) and left == right


def _scalars(record: Record) -> Iterable[tuple[str, object]]:
    metadata = record.metadata
    if not metadata:
        return ()
    found = []
    for field_name, value in metadata.items():
        if isinstance(value, _SCALARS) and not (isinstance(value, str) and len(value) > _MAX_TEXT):
            found.append((field_name, value))
            if len(found) >= _MAX_FIELDS:
                break
    return found


def root_operation(records: Iterable[Record], root: str | None) -> str | None:
    """The operation name of the tree's root execution, if a record names it."""
    if root is None:
        return None
    for record in records:
        if record.execution_id == root and record.operation is not None:
            return record.operation
    return None


class Baselines:
    """Sketches of recent successful executions, per root operation name (bounded)."""

    def __init__(self, interval_ns: int) -> None:
        self._interval = interval_ns
        self._lock = threading.Lock()
        self._sketches: OrderedDict[str, Sketch] = OrderedDict()
        self._learned_at: dict[str, int] = {}

    def due(self, operation: str, now: int) -> bool:
        """Whether a successful execution of ``operation`` at ``now`` should be sampled."""
        last = self._learned_at.get(operation)
        return last is None or now - last >= self._interval or now < last

    def learn(self, operation: str, records: Sequence[Record], now: int) -> None:
        """Fold one successful execution into the sketch of ``operation``."""
        steps: dict[str, None] = {}
        observed: dict[_Key, object] = {}
        for record in records:
            if len(steps) < _MAX_STEPS:
                steps.setdefault(record.event, None)
            for field_name, value in _scalars(record):
                observed.setdefault((record.event, field_name), value)

        with self._lock:
            self._learned_at[operation] = now
            previous = self._sketches.get(operation)
            values: dict[_Key, _Value] = {}
            if previous is None:
                values = {
                    key: _Value(value, 1, False)
                    for key, value in list(observed.items())[:_MAX_VALUES]
                }
                runs = 1
            else:
                values = dict(previous.values)
                for key, value in observed.items():
                    known = values.get(key)
                    if known is None:
                        if len(values) < _MAX_VALUES:
                            values[key] = _Value(value, 1, False)
                    elif known.volatile:
                        continue
                    elif _same(known.value, value):
                        values[key] = _Value(value, known.seen + 1, False)
                    else:
                        values[key] = _Value(value, known.seen + 1, True)
                runs = previous.runs + 1
            self._sketches[operation] = Sketch(operation, runs, tuple(steps), values)
            self._sketches.move_to_end(operation)
            while len(self._sketches) > _MAX_OPERATIONS:
                stale, _ = self._sketches.popitem(last=False)
                self._learned_at.pop(stale, None)

    def get(self, operation: str | None) -> Sketch | None:
        if operation is None:
            return None
        with self._lock:
            return self._sketches.get(operation)

    def clear(self) -> None:
        with self._lock:
            self._sketches.clear()
            self._learned_at.clear()
