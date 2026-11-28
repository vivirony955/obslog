# ADR-0007 — Evidence beyond the process: rings, baselines, seals, links and drills

- **Status:** Accepted
- **Date:** 2026-11-28
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` `FR-024`, `FR-034`, `CFG-012`, `DIAG-018..021`,
  `DIAG-011`, `PRIN-002`, `PRIN-008`, `NFR-SEC-002`
- **Depends on:** ADR-0003 (flight recorder), ADR-0004 (stored evidence), ADR-0006
- **Changes:** the incident document schema, 1.0 → 1.1 (additive)

## Context

After M9 the evidence survives the process's ordinary ways of ending. Five gaps remained
between "the evidence exists" and "the evidence is enough, trusted, and connected":

1. **A kill leaves nothing.** `SIGKILL`, the OOM killer and a crash in native code log
   no error first, so nothing triggers, and the recorder's memory goes with the process.
   These are the failures with the least other evidence.
2. **An incident does not say what is unusual.** The reader has to know what normal
   looks like. The evidence benchmark's causes are all ordinary-looking values
   (`map_version: 41`, `backoff_ms: 0`) that are only odd next to the successful runs.
3. **An incident cannot be trusted once it leaves.** It is copied into tickets and
   postmortems; nothing shows it is the document the process wrote.
4. **An incident stops at the service boundary.** When a downstream service fails, the
   caller's own trail is a separate story with no join key.
5. **Nobody checks the evidence until it is needed.** Whether an incident would hold
   what you need is discovered during the incident.

## Decision

**1 — `CrashRing` (`DIAG-018`).** A sink that writes each record into a fixed-size,
memory-mapped ring file. A memory copy into a shared mapping is in the operating
system's hands the moment it is made, so it survives any death of the process. Entries
are framed with a marker, a sequence number and a CRC32; the reader ignores the header's
head pointer, scans for markers, keeps entries whose checksum holds, and orders them by
sequence — so a torn write (a kill mid-copy) or a partly overwritten entry is skipped,
and the reader needs no trust in state the writer may not have finished. JSON escapes
`0x1e`, so the marker cannot occur inside a payload. A ring left by a previous run is
moved to `.prev`, never overwritten: a restart after a crash must not destroy the
evidence of the crash. `python -m obslog recover` builds incidents from a ring plus one
`last-moments` snapshot of its newest records — often the only evidence of a kill.
Error records ask for a sync to disk (at most once a second) to narrow the power-loss
window.

Rejected: appending JSON lines with `fsync` (a disk round trip per record, and an
unbounded file); a crash handler (`faulthandler` and signal handlers do not run on
`SIGKILL`). Cost, measured: about 8 µs per record, almost all serialization — so it is
opt-in, for hosts where kills are the failures that matter.

**2 — Baselines (`DIAG-019`).** The recorder samples successful executions of each root
operation (at most one per operation per second) and keeps a sketch: the events in
order of first appearance, and for each event its scalar fields and whether each value
was the same in every sample. An incident's `baseline` section lists fields that were
stable across at least two successful samples and differ now, steps the successful
executions had that this one did not reach, and steps they never had. Values that vary
between successful runs — ids, counters — are marked volatile and never compared.

It compares names and values for equality and interprets nothing (`PRIN-002`); the
values are already redacted (`NFR-SEC-002`). The diff is computed when the incident is
serialized, not on the hot path. On the evidence benchmark it names the causal field in
8 of 8 scenarios, among 1.2 flagged fields on average.

Rejected: diffing field *names* only (none of the benchmark's causes is a missing
field); statistical ranges for numbers (needs many samples and a notion of "normal" the
SDK should not have).

Limits, stated in the guide: with few samples a low-cardinality field can be equal by
chance and then flagged; the section carries `runs` so a reader can weigh it.

**3 — Integrity (`DIAG-020`).** Every incident carries `integrity`: a SHA-256 of its
canonical form (sorted keys, compact separators, UTF-8), or an HMAC-SHA256 when the
writer has a key (`IncidentDirectory(key=...)`, `OBSLOG_INCIDENT_KEY`). `python -m
obslog verify` checks documents. An unkeyed digest detects damage, not forgery; the
keyed one shows origin. The canonical form is Python's JSON encoding; a consumer in
another language must reproduce it — float formatting is the part to watch.

Rejected: signing with public-key cryptography (needs a dependency; `PRIN-010`); a hash
chain over the live record stream (a Record schema change for a guarantee few
deployments can use without an external anchor).

**4 — Links across services (`DIAG-021`).** `watch_incidents()` collects the ids of the
incidents raised inside a block — a list in the ambient context that the recorder
appends to on the emitting thread; it knows nothing about HTTP. On it:
`ASGICorrelationMiddleware(incident_header=...)` names the request's incident in a
response header (opt-in: an id is opaque but still something told to a client), and
`downstream_incident(headers)` on the caller logs `downstream.incident` with that id —
at `ERROR` by default, so the caller's recorder captures its own trail, joined to the
other side's by the id.

**5 — Drills (`FR-024`).** `obslog.testing.drill(work, expect=[...])` runs a unit of work
once to learn its `operation()` scopes, then once per scope raising `DrillFault` as the
scope is entered, and reports for each whether an incident captured it and which
expected fields it lacks. It patches `Logger.operation` only while it runs, so the hot
path pays nothing.

The incident schema becomes 1.1: `baseline` and `integrity` are optional and additive.
A consumer that validates with the 1.0 schema's `additionalProperties: false` rejects
them, so consumers should validate against the version a document names.

## Consequences

**Positive**
- A kill leaves the last records and an incident to read (`recover`).
- An incident points at the value that is unusual, not only at what happened.
- Incidents can be verified when they are read, and with a key, attributed.
- A failure across two services is two incidents joined by an id.
- Evidence gaps are found in CI, scope by scope.

**Negative / costs**
- The crash ring costs about 8 µs per record; it is opt-in.
- Incidents are about 100 tokens larger (the baseline and integrity sections): 1,358 →
  1,461 on the benchmark.
- Learning baselines adds a sketch per root operation (bounded: 256 operations, 512
  values each) and, once a second per operation, a pass over one successful tree.
- `drill` replaces a class attribute for its duration; it is a test tool and says so.
