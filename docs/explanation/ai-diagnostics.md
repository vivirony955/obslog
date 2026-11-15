# AI Diagnostics

obslog's defining goal is that its output lets an **external** AI agent reconstruct
execution and localize a root cause deterministically. The SDK never calls an LLM
(`PRIN-008`); it produces the evidence an agent consumes.

## The contract: the Record schema

Every record conforms to a published, versioned JSON Schema
(`schemas/obslog.record.schema.json`). Consumers — AI agents and tests — rely on it:
stable field names, stable types, and a `schema_version` that only evolves additively
within a major version. See the [Record schema reference](../reference/record-schema.md).

## Correlation → causal trees

Records carry `execution_id`, `parent_execution`, `trace_id`, and `span_id`. These form
a causal execution tree that spans sync and async boundaries. `operation()` scopes link
a child execution to its parent automatically.

Records in a nested scope also carry `root_execution`, the id of the root of their tree
(`CTX-006`). Parent links describe the *shape* of a tree; `root_execution` says which
tree a record belongs to — from that one record, even while enclosing scopes are still
running and have emitted nothing. A record's group key is `root_execution` if present,
otherwise `execution_id`, so a log store returns a whole unit of work with one query.

## Stable error identifiers

`error_code` is a stable, namespaced string suitable as a clustering/join key — the
handle an agent groups failures by. The SDK defines **no** codes itself; register your
own:

```python
from obslog.diagnostics import CodeRegistry, CheckCodes

codes = CodeRegistry()
codes.register("DB_TIMEOUT", category="timeout", retryable=True)

# In a pipeline, validate and annotate records against the registry:
from obslog.sinks import Pipeline, Stream

obslog.configure(sinks=[Pipeline([CheckCodes(codes, annotate=True)], Stream())])
```

## Diagnostic hints

A `hint` is application-supplied structured guidance, carried verbatim:

```python
from obslog.diagnostics import hint

log.error(
    "gateway.failed",
    error=exc,
    error_code="DB_TIMEOUT",
    hint=hint(category="timeout", retryable=True),
)
```

## Diagnostic bundles

A **bundle** serializes a correlated execution subtree into one deterministic document —
a flat, ordered `records` list plus a causal `executions` tree — for handoff to an agent
(schema: `schemas/obslog.bundle.schema.json`).

```python
from obslog.diagnostics import BundleSink
from obslog.processors import Redact
from obslog.sinks import Pipeline

bundle = BundleSink()
# Redact before the bundle so secrets never reach the exported evidence:
obslog.configure(sinks=[Pipeline([Redact(["password"])], bundle)])
...
agent_input = bundle.to_json(indent=2)
```

## Incidents: evidence for the executions that fail

A bundle is something you ask for. In production the evidence has to be captured without
being asked, and without shipping detail for every execution that went fine. The
**flight recorder** retains detail in bounded memory and, when an execution fails,
releases it to the stream and raises an **incident** — one self-contained document for
that execution tree (schema: `schemas/obslog.incident.schema.json`).

```python
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import Stream

recorder = FlightRecorder(Stream(), on_incident=IncidentDirectory("incidents"))
obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["password"])])
```

The incident document is shaped for a reader with a finite context window: each record
once, an outline of the execution tree that points at records by index and marks each
scope `ok`, `error`, or still `open`, the index of the record that triggered capture, the
stable `error_code`s it contains, and an honest count of anything a limit dropped. It is
delivered when the failure is first observed — so it survives a crash — and again, under
the same id, once the execution has settled. See the
[Flight recorder guide](../guides/flight-recorder.md).

## Evidence after the fact

Evidence outlives the process that wrote it. The same analysis runs on records that
were already stored — a file, a container's log, an export from a log store:

```bash
python -m obslog summary app.jsonl                   # what failed
python -m obslog incidents app.jsonl --json | agent  # one document per failure
```

`read_records`, `find_incidents` and `summarize` are the Python equivalents. See
[Working with stored logs](../guides/stored-logs.md).

## Is the evidence any good?

Part of that question can be answered without a model. A reader cannot find a cause
that is not in what it is given. The [evidence benchmark](evidence.md) injects eight
faults whose cause shows only in a `DEBUG` record and checks where that record ends up:
it is in every incident, in no `INFO` log, and the incident is about a fiftieth of the
size of the `DEBUG` log. A test asserts it on every change.

## What the SDK knows and does not know

Everything above is structural. The SDK decides what an incident is from severity,
`event`, `error_code` and scope completion — fields it defines itself. It never reads
your `metadata` to decide anything, defines no error codes, and never calls a model
(`PRIN-002`, `PRIN-008`). What your fields mean is between you and the consumer; a
`CodeRegistry` and `hint`s are how you tell it.

## Determinism & testing

Serialization is deterministic (sorted keys) given identical inputs, and always strictly
valid JSON: a non-finite float is written as the string `"NaN"` or `"Infinity"`, a value
`json` cannot encode falls back to a stable stand-in with no memory address in it, and a
structure it would reject (mixed-type keys, a cycle) is sanitized rather than costing the
record. For golden tests,
`obslog.testing.snapshot()` normalizes volatile fields (timestamps, ids, durations,
host/pid, stacks) while preserving correlation structure — the same id maps to the same
`<id:N>` token everywhere it appears.

## Why it works with OpenTelemetry

Severity numbers are OpenTelemetry-aligned from the start, so
`obslog.integrations.opentelemetry.record_to_otel` maps a record to an OTel log record
losslessly.
