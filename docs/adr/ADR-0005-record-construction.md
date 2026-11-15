# ADR-0005 — Build records by installing the instance dictionary

- **Status:** Accepted
- **Date:** 2026-11-14
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` §15.1, `NFR-PERF-003`, `NFR-PERF-005`, `NFR-PERF-008`,
  `SCHEMA-004`, `PRIN-001`, `PRIN-005`
- **Supersedes:** —

## Context

The flight recorder (ADR-0003) made the cost of *building* a record matter more than
the cost of writing one: a retained record is never serialized, but it is always built.
Measured, building dominated an emit, and one thing dominated building.

`Record` is a frozen dataclass with 26 fields. The `__init__` Python generates for a
frozen dataclass cannot assign attributes normally, so it assigns every field through
`object.__setattr__` — 26 calls per record, most of them storing `None`.

| Step (CPython 3.13, one machine) | Before | After |
|---|---:|---:|
| Construct the Record | 4.4 µs | 0.5 µs |
| Format the timestamp | 1.4 µs | 0.5 µs |
| Resolve the level's text and number | 0.34 µs | 0.07 µs |

## Options considered

**1 — `slots=True`.** Not available: it needs Python 3.10 and obslog supports 3.9. It
also does not remove the per-field `object.__setattr__`.

**2 — Drop `frozen=True`.** Rejected: `SCHEMA-004` requires records to be immutable,
and sinks, processors and the recorder all rely on it.

**3 — A hand-written class** with `__slots__` and a plain `__init__`.
Rejected: it gives up `dataclasses.fields`, `replace`, `asdict` and generated equality,
which the tests, the snapshot helpers and third-party code may use, for a gain smaller
than option 5's.

**4 — Keep the frozen dataclass; set only the fields that are present**, one
`object.__setattr__` each, skipping the ones that are `None`.
Rejected, narrowly. It keeps CPython's compact attribute layout (see *Consequences*)
but is still eight times slower to construct than option 5.

**5 — Keep the frozen dataclass; bypass its `__init__` on the hot path.**
Selected.

## Decision

`Record._of(fields)` creates the instance with `object.__new__` and installs `fields`
as its `__dict__` in a single `object.__setattr__` call. Only fields that are set are
stored; every other field resolves to its class-level default, which the dataclass
already defines as `None`. `Record._evolve(**changes)` copies a record the same way.

The public constructor `Record(...)` is unchanged and behaves as before. A record built
either way compares equal, has the same `repr`, works with `dataclasses.replace`,
`asdict` and `fields`, pickles, and still raises `FrozenInstanceError` on assignment.
These equivalences are asserted by tests.

Alongside it:

- the default clock formats the date and time once per second and appends the
  microseconds, instead of building and formatting a `datetime` per record. The
  fractional part is now always written, so timestamps have one width and sort as text;
- the `Logger` routes each field in a single pass instead of copying every reserved
  field out through a helper;
- a processor that changes nothing returns the record it was given (`Redact` used to
  rebuild every record that had metadata).

## Consequences

**Positive** — interleaved A/B against the previous release, best of six rounds:

| Call | Before | After | Speed-up |
|---|---:|---:|---:|
| Enabled emit, three fields | 15.9 µs | 3.6 µs | 4.4× |
| Enabled emit, no fields | 14.7 µs | 2.8 µs | 5.2× |
| Emit from a bound logger | 14.9 µs | 4.4 µs | 3.4× |
| Emit inside a context | 13.4 µs | 3.7 µs | 3.6× |
| An operation scope | 23.3 µs | 11.4 µs | 2.0× |
| Disabled emit (unchanged path) | 0.33 µs | 0.28 µs | — |

- Capturing at `DEBUG` with the flight recorder costs correspondingly less CPU.

**Negative / costs**
- **A record that is kept takes more memory.** Attributes assigned one by one share
  their key table across all instances of a class, which is very compact; a dictionary
  installed whole is an ordinary dictionary. Measured for a record with 15 fields set:

  | Construction | Time | Memory per retained record |
  |---|---:|---:|
  | Generated `__init__` | 2,441 ns | 353 bytes |
  | One `object.__setattr__` per field that is set (option 4) | 1,306 ns | 353 bytes |
  | Install the dictionary (chosen) | 168 ns | 816 bytes |

  Most records are never kept — they are formatted, written and dropped — so for them
  this cost does not exist and the saving is free. It is paid by what retains records:
  the flight recorder, `Batching`, `MemorySink`. All of those are bounded by
  configuration; the flight recorder's default bound of 10,000 records is about 10 MB
  rather than 5. Where memory is tighter than CPU, lower `max_records`.
- `vars(record)` and `record.__dict__` hold only the fields that are set. Read fields
  as attributes, or use `to_dict()`; do not rely on `__dict__`.
- The technique depends on `Record` having an instance dictionary. Adding `__slots__`
  to it would break `_of` — the test that asserts the equivalences would fail first.
- A timestamp from the default clock always has six fractional digits, where
  `datetime.isoformat()` drops them when they are zero. Both are valid ISO-8601; a
  consumer must already accept both, since a custom clock may produce either.

**Follow-ups**
- An error record is still dominated by rendering the traceback (1.2× only).
