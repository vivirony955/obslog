# ADR-0002 — Add `root_execution` to the Record (schema 1.1)

- **Status:** Accepted
- **Date:** 2026-11-12
- **Deciders:** obslog maintainers
- **Spec refs:** `PRODUCT.md` §8 (Record), §11 (Context), `CTX-004`, `CTX-006`,
  `SCHEMA-006`, `SCHEMA-008`, `SCHEMA-009`, `DIAG-002`
- **Supersedes:** —

## Context

A record carries `execution_id` and `parent_execution`: its own execution and that
execution's *immediate* parent. `CTX-004` and `DIAG-002` promise that this is enough to
reconstruct a causal execution tree. It is, but only **after every scope in the tree has
emitted a record of its own** — and an `operation()` scope emits its first record when it
completes, unless the application happens to log inside it.

So a scope that has not emitted yet is invisible, and the tree is not connected:

```python
with obslog.context(execution_id="request"):
    log.info("request.received")  # execution "request"
    with log.operation("checkout"):  # a wrapper: logs nothing itself
        with log.operation("charge"):
            raise TimeoutError  # ERROR: execution "charge", parent "checkout"
```

At the moment the failure is observed, the records in hand are `request.received`
(execution `request`, no parent) and the `charge` completion (parent `checkout`).
Nothing says `checkout` belongs to `request` — that link exists only in a record
`checkout` has not written yet. Building a bundle from those records yields two unrelated
roots. The same gap appears whenever a record is missing for any other reason: sampling,
loss in transit, a partial query, eviction from a buffer.

This matters beyond bundles. Any consumer that wants "everything about this unit of
work" — a flight recorder deciding what to retain (ADR-0003), an agent fetching evidence
from a log store, a sampler that must keep or drop executions whole — needs a key that is
present on every record, not a join that only works on complete data.

## Options considered

**A — Keep parent links only; consumers reconstruct the tree.**
Rejected. It cannot work while a scope is in flight, which is exactly when a failure is
being diagnosed, and it needs an iterative join over all records in the best case.

**B — Emit a record when an operation starts.**
Rejected as the fix for this problem. It changes the emitted stream for every user
(a second record per operation, or one hidden at a level that then has to be captured),
and it still depends on joins and still breaks when a record is missing. It may be worth
having for other reasons — evidence of what was in flight at a crash — and is left open.

**C — Reuse `trace_id`, generating one when the application supplies none.**
Rejected. `trace_id` is the application's *distributed* trace id: synthesizing a local
one sends backends looking for a trace that does not exist. A root established with
`obslog.context(execution_id=...)` cannot be made to carry it. And one distributed trace
can legitimately span several local execution trees (a retried request), which are not
one unit of work.

**D — Carry the full ancestor path on every record.**
Rejected. It grows with depth — 32 characters per level, on every record.

**E — Pass the lineage out of band** (a side table keyed by `contextvars`, or a provider
hook that tells sinks when a scope opens).
Rejected. It is a second channel beside the Record, which `FR-006` rules out; it does
not survive serialization, so nothing downstream of the process could use it; and
third-party sinks could not rely on it.

**F — Add one optional reserved field naming the root of the tree.**
Selected.

## Decision

Add the optional reserved field **`root_execution`**: the `execution_id` of the root of
the causal tree a record belongs to.

- **Absent means "this execution is the root."** A record whose own execution is the
  root omits the field, exactly as a root omits `parent_execution`. The group key of any
  record is therefore `root_execution` if present, otherwise `execution_id`. Roots stay
  as small as they were, and a root created by `obslog.context(execution_id=...)` needs
  no special treatment.
- **`operation()` maintains it.** A nested scope sets it to the enclosing execution when
  the ambient context has none, and otherwise inherits it unchanged through the ambient
  context, so every depth names the same root.
- **It is a reserved, promotable field** like the other correlation ids: an application
  that links executions by hand (for example across a thread hand-off) may pass
  `root_execution=` itself.
- **Schema.** `schema_version` becomes `"1.1"`. The change is additive (`SCHEMA-008`): a
  new optional field, nothing renamed, retyped or made required. In the dataclass the
  field is declared after the 1.0 fields so their positional order is unchanged; its
  place in serialized output is after `parent_execution`.
- **Carried through:** `obslog.testing.snapshot` normalizes it like the other ids, and
  `record_to_otel` exports it as an attribute.

## Consequences

**Positive**
- A unit of work can be grouped from any single record, in one dictionary lookup, with
  scopes still in flight and with records missing.
- A log store can return a whole execution tree with one indexed query
  (`execution_id = X OR root_execution = X`) instead of following parent links.
- It makes the flight recorder (ADR-0003) exact rather than best-effort, and makes
  execution-consistent sampling possible later.

**Negative / costs**
- About 50 more bytes on every record emitted inside a nested scope.
- Golden snapshots that include nested operations gain a field and must be regenerated.
- A consumer that validates strictly against the 1.0 JSON Schema (which forbids
  additional properties) must move to 1.1. `SCHEMA-006` already requires consumers to
  ignore reserved fields they do not know.

**Follow-ups**
- `build_bundle` could use the field to attach a subtree whose parent has not emitted,
  instead of presenting it as an unrelated root.
- A sampler that decides per execution tree rather than per record.
