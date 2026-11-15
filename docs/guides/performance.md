# Performance Guide

obslog is designed to be cheap when idle and predictable under load (PRODUCT.md §15.1,
`NFR-PERF-001..008`). Optimization decisions are measurement-driven (`PRIN-001`); this
guide gives the model, the numbers, and how to measure your own.

All figures are from one machine on CPython 3.13. Treat them as ratios, not absolutes.

## What a log call costs

| Call | Cost |
|---|---:|
| Disabled — the level is below the threshold | about 0.3 µs |
| Enabled, record built and handed to a sink | about 3–4 µs |
| An `operation()` scope, entered and left | about 11 µs |
| A record carrying an exception | dominated by rendering the traceback |

Formatting and writing come on top of an enabled emit: serializing a record to JSON and
writing the line roughly doubles it.

### Pay for what you use

A log call whose level is below the active threshold **short-circuits before building a
record or evaluating any lazy field** (`NFR-PERF-001`) — the gate is a single integer
comparison, about ten times cheaper than an enabled emit.

```python
# `expensive()` runs only if DEBUG is enabled:
log.debug("cache.snapshot", state=obslog.lazy(expensive))
```

Wrap any costly field value in `obslog.lazy(...)` (`API-007`) so it is computed only
when the record is actually emitted. A lazy field that raises does not raise into your
code: the field records what went wrong (`API-019`).

### Building a record

On an enabled emit the record is built once and passed to sinks by reference
(`NFR-PERF-003`). Only the fields that are set are stored, so the cost follows what you
log rather than the size of the schema (`NFR-PERF-008`); the `resource` mapping is
shared rather than copied; the timestamp is formatted once per second and completed per
record. Together these made an enabled emit about four times faster than in 0.1.0
([ADR-0005](../adr/ADR-0005-record-construction.md)):

| Call | 0.1.0 | Now | Speed-up |
|---|---:|---:|---:|
| Enabled emit, three fields | 15.9 µs | 3.6 µs | 4.4× |
| Enabled emit, no fields | 14.7 µs | 2.8 µs | 5.2× |
| Emit from a bound logger | 14.9 µs | 4.4 µs | 3.4× |
| Emit inside a context | 13.4 µs | 3.7 µs | 3.6× |
| An operation scope | 23.3 µs | 11.4 µs | 2.0× |

Source-location capture (`capture_caller=True`) inspects the stack and is **opt-in**
because of its cost (`NFR-PERF-004`).

### Cheap context

`bind()` returns a new logger holding only the merged context delta (`NFR-PERF-002`);
it does not touch sinks or build records. Ambient `context()` uses `contextvars`, which
is O(1) to read on the hot path.

### Processors

A processor that changes nothing passes the record on untouched — `Redact` copies a
record only when it masked something. Scanning text for secrets costs one regular
expression pass per string value; turn it off with `scan_text=False` if you mask by key
only.

## High-volume delivery: `Batching`

For sinks backed by expensive I/O (network exporters, disk), wrap them in
`obslog.sinks.Batching` to amortize flushes (`NFR-PERF-006`). It buffers records and
flushes by size and/or on a background interval, and prefers a downstream
`emit_batch(records)` method when present — the `File` sink has one. Batching is an
*optional sink concern*; it does not change the core `Sink` contract (`FR-005`).

```python
from obslog.sinks import Batching, File

with Batching(File("app.jsonl"), max_batch=500, flush_interval=1.0) as sink:
    obslog.configure(sinks=[sink])
    ...  # flushed on size, interval, close(), and at process exit
```

A batch flushed because it is full is written on the thread that logged the last
record. Call `obslog.flush()` before a process stops without a clean exit.

## Detail only when it matters: the flight recorder

Shipping `DEBUG` continuously is rarely affordable; not having it when something fails
is expensive in a different way. The [flight recorder](flight-recorder.md) retains
detail in bounded memory and ships it only for executions that fail.

It trades CPU for volume, and it is worth knowing which way before you turn it on. A
retained record is never serialized or written, but it is still **built**. On a
synthetic workload (2,000 requests, 20 `DEBUG` and 3 `INFO` records each inside nested
operations, 2% failing):

| Configuration | Records shipped | Bytes shipped | CPU per request |
|---|---:|---:|---:|
| `DEBUG` always on | 49,960 | 22.5 MB | 321 µs |
| `INFO` only | 9,960 | 3.9 MB | 82 µs |
| Flight recorder (capture `DEBUG`, ship `INFO`) | 10,760 | 4.3 MB | 233 µs |

So: 81% less volume than always-on `DEBUG` with the full trail kept for every failure,
at 27% less CPU than always-on `DEBUG` and about 2.8 times the CPU of `INFO`-only.

The recorder's own work is constant per record — about 1 µs, whatever the buffer holds
— and a trigger costs in proportion to its own execution tree, never to the whole
buffer (`NFR-PERF-007`). A retained record takes about 1 KB of memory. If CPU is the
constraint, keep the provider at `INFO` and use the recorder for its incidents alone.

## Measuring

The benchmark suite lives in `tests/benchmarks/` and is deselected from the normal test
run. Run it explicitly:

```bash
pytest tests/benchmarks -m benchmark
```

CI runs it on every push and uploads the results, so regressions in the enabled-emit,
disabled-emit, `bind`, context, and flight-recorder paths are visible over time
(`NFR-PERF-005`).

Benchmarks drift with machine load. To compare two versions, run them alternately and
keep the best time of each, rather than comparing two runs made at different moments.
