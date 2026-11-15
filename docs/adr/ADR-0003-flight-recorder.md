# ADR-0003 — Tail-triggered flight recorder and the incident document

- **Status:** Accepted
- **Date:** 2026-11-12
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` §13.1, `DIAG-006`, `DIAG-009..014`, `CFG-009`,
  `NFR-PERF-007`, `FR-005`, `FR-006`, `NFR-SEC-002`, `NFR-MAINT-004`, `PRIN-002`,
  `PRIN-008`
- **Depends on:** ADR-0002 (`root_execution`)
- **Supersedes:** —

## Context

obslog exists to produce the evidence that lets an external agent localize a root cause.
The evidence that does that is the detailed kind — `DEBUG` and `TRACE` records: inputs,
intermediate values, each step of a call. It is also the evidence production systems
switch off, because shipping it continuously costs too much in volume and noise. The
result is that when something fails, the records that would explain it were never
emitted.

Three things in the SDK as delivered (M0–M6) fell short of closing that gap:

- **`BundleSink` cannot run in production.** It keeps every record forever and produces
  a bundle only when asked. It is a tool for tests and batch jobs.
- **`Sample` destroys the trees it is meant to thin.** It decides per record, so a
  sampled execution keeps an arbitrary subset of its records. Measured at rate 0.5,
  168 of 200 four-record executions kept only some of their records.
- **The bundle is heavier than it needs to be.** Each record is embedded twice (flat and
  in the tree); measured, a bundle is 2.17 times the size of its records.

## Options considered

**1 — Ship everything and filter downstream.**
Rejected as the SDK's answer. The application still pays to serialize and transport
every record, and tail-based filtering then needs infrastructure many deployments — an
edge device, an on-premise appliance, a batch job — do not have.

**2 — Sample per record (`Sample`).**
Rejected: see above. The cost falls, and so does the property the product is built on.

**3 — A global buffer flushed on error** (the standard library's `MemoryHandler`).
Rejected. One buffer for the whole process mixes unrelated executions; it flushes when
full, so it delays volume rather than reducing it; and a flush is unbounded.

**4 — A mechanism in the core** (a second pipeline, or buffering inside the provider).
Rejected by `FR-005` and `FR-006`: buffering is an optional sink concern and there is one
pipeline.

**5 — A sink that retains per execution tree and releases on a trigger.**
Selected.

## Decision

Add `obslog.diagnostics.FlightRecorder`, an ordinary sink that wraps the live sink.

**Retain everything, ship the live level.** Every record is kept in bounded memory,
grouped by execution tree. Records at or above `live_level` are forwarded as they are
emitted; the rest are held.

**Release on a trigger.** When a record satisfies the trigger — severity at or above
`ERROR` by default, or an application predicate such as "this operation took more than
two seconds" — the retained records of that record's tree are forwarded in emission
order, ahead of the trigger. The tree then stays verbose for a `linger` window. No record
is ever forwarded twice.

**Raise an incident.** The tree's evidence is handed to the application's handlers as an
`Incident`.

The decisions inside that design:

- **Group by `root_execution`, not by following parent links.** A scope that has not
  emitted is invisible to parent links, so the tree cannot be assembled at the moment of
  failure (ADR-0002). Grouping by the root key is exact and costs one lookup per record.

- **Deliver each incident twice, under one id.** First at the trigger, so the evidence is
  on disk before the failure can take the process down (`final: false`). Again when the
  tree has settled, now with what followed (`final: true`). The first implementation
  delivered only at the trigger, and running it on a realistic handler showed the cost:
  the application's own error record — the one carrying the stable `error_code`, the
  primary join key (`DIAG-003`) — is logged *after* the innermost failure, so it was
  missing from every incident. Delivering only once settled was also rejected: a hard
  kill in between would lose the incident entirely.
  A tree settles when its root operation completes, else when `linger` has passed, else
  on `flush()`/`close()` or interpreter exit. No timer thread is used; the window is
  checked when the next record arrives.

- **A new document, not a bundle 1.1.** The bundle schema embeds records in tree nodes
  and forbids additional properties; pointing nodes at indices instead would break every
  bundle consumer. The incident document has its own schema and version
  (`schemas/obslog.incident.schema.json`): each record once, an outline that refers to
  records by index and says whether each scope had finished, the resource stated once,
  the error codes listed, and counts of what is missing. `Incident.bundle()` still gives
  the classic bundle.

- **Never amplify a failure.** A failure storm is when a system can least afford extra
  work. Triggers within a tree's `linger` window are coalesced into one incident;
  incidents sharing a fingerprint are held to one per `dedup_interval`; a global ceiling
  applies whatever the fingerprint; the handling of a trigger is proportional to its own
  tree, never to the whole buffer (`NFR-PERF-007`).

- **Say what is missing.** Memory limits drop the oldest evidence. Every drop is counted
  and reported — `truncated` and `suppressed` on the incident, counters on the recorder —
  so a consumer knows when the evidence is incomplete (`DIAG-012`).

- **Redact by composition.** The recorder does not redact. Processors run in front of
  it, so what it retains, releases and hands over is already redacted (`NFR-SEC-002`).

- **Stay domain-agnostic.** The default trigger and fingerprint read only reserved
  fields: severity, `event`, `error_code`, error type (`DIAG-013`).

- **Handlers run on the emitting thread, outside the lock.** Synchronous delivery is what
  makes the first delivery durable. A handler that raises is isolated; an incident is
  still delivered when the live sink fails; a handler that logs cannot re-trigger the
  recorder it is running in (`DIAG-014`).

The provider level becomes the *capture* level: a record has to be built to be retained.

## Consequences

**Positive** — measured on a synthetic workload (2,000 requests, 20 `DEBUG` and 3 `INFO`
records each inside nested operations, 2% failing; JSON lines; one machine, CPython
3.13):

| Configuration | Records shipped | Bytes shipped | CPU per request |
|---|---:|---:|---:|
| `DEBUG` always on | 49,960 | 22.5 MB | 619 µs |
| `INFO` only | 9,960 | 3.9 MB | 145 µs |
| Flight recorder (capture `DEBUG`, ship `INFO`) | 10,760 | 4.3 MB | 433 µs |

(These are the figures at the time of this decision. ADR-0005 later made building a
record several times cheaper; the current figures are in the Performance guide. The
volumes are unchanged.)

- Shipped volume falls by 81% against always-on `DEBUG`, while every failing request
  still has its full `DEBUG` trail — in the stream, and in an incident document.
- The recorder itself adds about 1.2 µs per record, against roughly 11 µs to build one.
- It needs no backend: with `IncidentDirectory` the evidence is a bounded set of files.

**Negative / costs**
- **It trades CPU for volume.** Retained records are still built, so on this
  debug-heavy workload the recorder costs about three times the CPU of `INFO`-only
  logging (and 30% less than always-on `DEBUG`). Where CPU is the constraint, capture at
  `INFO` and keep the incidents; where volume is, capture at `DEBUG`.
- **Memory.** About 1 KB per retained record: roughly 10 MB at the default bound of
  10,000 records (ADR-0005 explains why it is not half that).
- **Arrival order.** Released records reach the stream after later ones. Their
  timestamps are unchanged; a consumer orders by timestamp, as it should.
- **A tree rooted by `obslog.context()` has no end marker**, so its final delivery waits
  for `linger`. A tree rooted by an `operation()` settles when that operation completes
  (`OQ-5`).
- **One execution for the life of a process is one tree.** Its retention is a single
  ring and one failure makes all of it verbose. Executions should be scoped to units of
  work.

**Follow-ups**
- Scope each ASGI request as an operation so its incident settles when it ends (`OQ-5`).
- Cheaper record construction: it now bounds what capture costs.
- Building incidents offline from stored JSON lines, for evidence that has left the
  process.
