# ADR-0004 — Stored evidence: reading records back, replaying them, and a command line

- **Status:** Accepted
- **Date:** 2026-11-14
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` §13.2, `FR-030..033`, `DIAG-015`, `SCHEMA-006`, `PRIN-002`,
  `PRIN-008`, `PRIN-010`, `NG-1`
- **Depends on:** ADR-0002 (`root_execution`), ADR-0003 (flight recorder)
- **Supersedes:** —

## Context

Through M7 every analysis obslog offered — bundles, incidents — ran inside the process
that emitted the records, on records still in memory. That is not where evidence
usually is when someone needs it. It is in a file on a device, in a container's log, in
a log store, on another machine, a day later. A team that already has JSON lines could
not get an incident out of them, and a team evaluating obslog had to wire it into a
service before seeing what it produces.

The SDK had a writer for its schema and no reader.

## Options considered

**1 — Leave reading to consumers.** The schema is published; anyone can parse it.
Rejected. Every consumer would re-implement grouping by execution tree, the completion
rule, the incident budget and the settling rules, and each would get them slightly
differently. The analysis is the product; it should exist once.

**2 — A separate package for tooling.**
Rejected for now. The reader needs nothing but the standard library and the classes the
SDK already has, so splitting it buys a second release train and no isolation. The
layering leaves room to split later: `obslog.cli` is imported by nothing.

**3 — A query engine or a server** over stored logs.
Rejected: `NG-1`. obslog is not a log store. It reads a stream it is handed.

**4 — Read records back and replay them through the same recorder.**
Selected.

## Decision

- **`Record.from_dict`** rebuilds a record from its serialized form. It accepts any
  record of schema major version 1 and ignores reserved fields it does not know
  (`SCHEMA-006`), so a reader does not have to be upgraded in step with every writer.
  It checks required fields and types, and names the field when it rejects a record.

- **`read_records`** reads a file, or any iterable of lines or decoded objects. It is
  lenient by default, because log streams are shared: blank lines and lines from other
  programs are skipped. It sees through what collectors add — a prefix in front of the
  JSON object (`kubectl logs --timestamps`, the CRI format) and Docker's `json-file`
  wrapper. `strict=True` raises instead, naming the line.

- **`find_incidents`** replays records through `FlightRecorder` itself, not through a
  second implementation of its rules. Records carry their own monotonic timestamps, so
  the `linger` window is evaluated on record time and the replay gives what the live
  recorder would have given. Three things differ, deliberately:
  - nothing is withheld — de-duplication and the rate limit are off, because there is
    no storm to survive after the fact;
  - records of different processes (told apart by `resource`) are replayed separately,
    since their monotonic clocks are unrelated;
  - incident ids are sequential, so the same input always produces the same documents.

- **`summarize`** counts levels, events and error codes and lists the execution trees
  that failed: the question asked before "show me the incident" is "what is in here".

- **`python -m obslog`** (`summary`, `incidents`, `incident`, `validate`) puts the above
  on a command line that reads files or standard input, so it composes with
  `kubectl logs`, `docker logs` and a log store's export. `validate` makes the schema
  usable as a contract for producers written in other languages.

- **An evidence benchmark** (`evals/evidence.py`, `DIAG-015`) injects faults with known
  causes and measures whether the cause is in each kind of evidence and at what size.
  It needs no model. A hook lets a user put the same evidence to an agent of their own;
  that code is outside the package.

## Consequences

**Positive**
- Incidents can be built from logs that already exist, on any machine, with one
  command and no change to the service that wrote them.
- One implementation of the rules. A fix to the recorder is a fix to the replay.
- Evaluating obslog no longer requires adopting it first.
- The central claim — an incident contains the decisive evidence at a fraction of the
  size — is asserted by a test, not by prose.

**Negative / costs**
- **A replay is only as good as what was stored.** If `DEBUG` was never shipped, an
  offline incident holds `INFO` and above: structure and correlation, not the detail a
  live recorder would have kept. The live recorder is still how detail is captured.
- **Whole-stream replay holds the stream in memory**, bounded by the recorder's limits
  (generous by default offline). Very large inputs should be filtered first.
- The reader is now a second consumer of the Record schema inside the SDK, so a schema
  change has one more place to touch (`from_dict`'s field table).

**Follow-ups**
- An agent-facing server over a directory of incidents.
- Reading the bundle format back.
