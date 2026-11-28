# Flight Recorder Guide

The detail that explains a failure — `DEBUG` records, inputs, each step of a call — is
the detail production systems cannot afford to ship all the time. The **flight recorder**
keeps that detail in bounded memory and ships it only for the executions that fail
(PRODUCT.md §13.1, `DIAG-009..014`; rationale in
[ADR-0003](../adr/ADR-0003-flight-recorder.md)).

For every execution that fails you get two things:

- its full detail **in the log stream**, released ahead of the error;
- an **incident**: one self-contained, redacted document for an AI agent or a human.

Executions that succeed cost you only the level you already ship.

## Quick start

```python
import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import Stream

recorder = FlightRecorder(
    Stream(),  # the live stream
    live_level="INFO",  # shipped as it happens
    on_incident=IncidentDirectory("incidents"),  # one document per failure
)
obslog.configure(
    level="DEBUG",  # the capture level: what is built and retained
    sinks=[recorder],
    processors=[Redact(["password", "token", "card"])],
)
```

Then log as usual. Scope each unit of work so its records form one execution tree:

```python
log = obslog.get_logger(__name__)

with log.operation("handle_order") as op:
    op.set(order_id=7)
    log.debug("cart.loaded", items=3)  # retained; shipped only if this order fails
    charge()
```

The provider level is the **capture level** — a record has to be built to be retained —
and `live_level` decides what is shipped as it happens. Put every live sink *behind* the
recorder (`FlightRecorder(Multi(a, b))`); a sink beside it receives the capture level.

## Without code

For an application that loads its configuration with `configure_from_file()` or
`configure_from_env()`, a platform team can switch the recorder on from outside
(`CFG-009`):

```yaml
level: INFO            # shipped as it happens
capture_level: DEBUG   # retained, released when an execution fails
incident_dir: /var/log/checkout/incidents
redact: [password, token, card]
```

```bash
OBSLOG_CAPTURE_LEVEL=DEBUG OBSLOG_INCIDENT_DIR=/var/log/checkout/incidents
```

`incident_dir` on its own keeps the provider at `level` and still writes an incident per
failure — the cheapest way to start. Neither key can be combined with `sample_rate`:
sampling would throw away the evidence the recorder exists to keep.

## How it decides

| Term | Meaning |
|---|---|
| **Execution tree** | All records of one unit of work: a root execution and the scopes nested under it. Identified by `root_execution`, or `execution_id` for the root itself. Records with no execution share one *unscoped* tree. |
| **Live level** | Records at or above it are forwarded as they are emitted. |
| **Trigger** | What marks a failure. A level (`ERROR` by default) or a predicate. |
| **Release** | On a trigger, the tree's retained records are forwarded in emission order, ahead of the trigger. Nothing is ever forwarded twice. |
| **Linger** | For this many seconds after a trigger the tree stays verbose, and further triggers in it are the same incident. |

Released records arrive in the stream after later ones. Their timestamps are unchanged,
so order by timestamp, not by arrival.

## Incidents

An incident is delivered to your handlers **twice, under one `incident_id`**:

1. **At the trigger** (`final=False`), synchronously, before the failure propagates any
   further. If the process dies a moment later, this much is already safe.
2. **When the tree has settled** (`final=True`), now including what followed the
   trigger: the failure unwinding through the enclosing scopes, and your own error
   record with its stable `error_code`.

A tree settles when its root `operation()` completes; otherwise when `linger` has passed
(noticed when the next record arrives); otherwise on `recorder.flush()`, `close()`, or
interpreter exit. When nothing can follow — `linger=0`, or the trigger *is* the root
operation failing — there is a single, final delivery.

`IncidentDirectory` handles both: the file is named after the incident id, so the final
document replaces the first. Writes are atomic and the directory is bounded
(`max_files`). A handler of your own decides which delivery it wants:

```python
def notify(incident):
    if not incident.final:
        return  # wait for the complete evidence
    send_to_agent(incident.to_json())


recorder = FlightRecorder(Stream(), on_incident=[IncidentDirectory("incidents"), notify])
```

Handlers run on the emitting thread. Keep them quick, or hand off to a queue. A handler
that raises is isolated and counted; it never reaches your call site.

### The document

`incident.to_json()` produces a deterministic document
(schema: `schemas/obslog.incident.schema.json`). Abbreviated:

```json
{
  "incident_version": "1.0",
  "incident_id": "18e7507adf105f2c91da2f979de3a5b3",
  "fingerprint": "charge:TimeoutError",
  "final": true,
  "root": "18e75012d6a477645a9c0460e46884c0",
  "trigger": 3,
  "path": ["18e7…84c0", "18e7…8908", "18e7…f9fc"],
  "error_codes": ["GATEWAY_TIMEOUT"],
  "resource": {"service.name": "checkout", "host.name": "web-3"},
  "stats": {"record_count": 6, "execution_count": 3, "truncated": 0, "suppressed": 0},
  "executions": [
    {
      "execution_id": "18e7…84c0", "operation": null, "status": "open", "records": [0, 1, 5],
      "children": [
        {
          "operation": "checkout", "status": "error", "records": [4],
          "children": [{"operation": "charge", "status": "error", "records": [2, 3]}]
        }
      ]
    }
  ],
  "records": ["… each captured record once, in emission order …"]
}
```

It is built for a reader with a finite context window:

- every record appears **once**; `executions` is an outline that points at records by
  index and says whether each scope finished (`ok`, `error`) or was still `open`;
- `trigger` and `path` say where the program was when the failure was observed;
- `error_codes` lists the stable join keys to route and cluster by;
- `resource` is stated once instead of on every record;
- `truncated` and `suppressed` say what is **missing** — see below.

Records inside the document are ordinary Records, so a consumer that knows the Record
schema needs nothing new to read them. `incident.bundle()` gives the same evidence as a
classic diagnostic bundle.

## Triggers and fingerprints

A trigger can be any predicate over a record. Slow operations are a natural one, since an
operation's completion record carries `duration_ns`:

```python
SLOW = 2_000_000_000  # two seconds, in nanoseconds


def failed_or_slow(record):
    return record.severity_number >= obslog.Level.ERROR or (record.duration_ns or 0) > SLOW


recorder = FlightRecorder(Stream(), trigger=failed_or_slow)
```

The **fingerprint** groups incidents of the same kind. By default it is the trigger's
`event` plus its `error_code` (or the error type): `charge:GW_TIMEOUT`. Pass
`fingerprint=` to group differently.

## Staying safe under load

A failure storm is when a system can least afford extra work, so the recorder is built
not to amplify one (`DIAG-012`):

| Option | Default | What it bounds |
|---|---|---|
| `max_records` | 10,000 | Retained records in total. The least recently active trees are evicted first. |
| `max_bytes` | 32 MB | The estimated memory of retained records, enforced the same way. A tree over it on its own loses its oldest records. |
| `max_records_per_tree` | 1,000 | One tree. Its oldest records are dropped first. |
| `max_incident_records` | 500 | One incident document. The failing execution, its ancestors and descendants are kept first; a quarter is held back for what follows the trigger. |
| `linger` | 10 s | One failure unwinding through nested scopes is one incident. |
| `dedup_interval` | 60 s | At most one incident per fingerprint in this interval. |
| `max_incidents_per_minute` | 30 | All incidents, whatever their fingerprint. |

Nothing is dropped silently. An incident's `truncated` counts records of its tree that a
limit removed, and `suppressed` counts incidents with the same fingerprint that were
withheld since the last one — which also tells you how often the failure is recurring.
`recorder.stats()` reports the same for the recorder as a whole:

```python
recorder.stats()
# {'buffered': 812, 'bytes': 701440, 'trees': 37, 'open': 1, 'pending': 0,
#  'forwarded': 15230, 'released': 96, 'triggers': 9, 'incidents': 4,
#  'coalesced': 4, 'suppressed': 1, 'dropped': 0, 'handler_errors': 0,
#  'undelivered': 0}
```

A record with a few short fields takes about 1 KB; one carrying a large payload takes
what the payload takes, which is why memory is bounded in bytes as well as in records.
The size is an estimate — the text and containers a record carries, within about 30% —
and costs 0.4–1.5 µs per retained record; `max_bytes=None` turns it off. Lower both
bounds on a constrained device.

## Where handlers run

| `delivery=` | Handlers run | Trade |
|---|---|---|
| `"inline"` (default) | on the thread that logged the record, before the call returns | The first delivery is durable at once, even if the process dies next; the request waits for the handler. |
| `"background"` | on one thread owned by the recorder | Nothing waits for a handler, and a window that passes while the process is quiet still settles; up to 256 incidents queue, beyond that they are counted as `undelivered`. |

Either way the two deliveries of an incident arrive in order, and `flush()` returns
once they are out — or, for a handler that never returns, after five seconds.

## What differs from success

An incident shows what the failing execution did. To see what is *unusual* about it you
need to know what normal looks like — and the recorder has just watched the same
operation succeed. It samples successful executions of each root operation (at most one
per operation per `baseline_interval`, a second by default) and each incident carries a
`baseline` section:

```json
"baseline": {
  "operation": "handle_request",
  "runs": 14,
  "changed": [
    {"event": "router.shard_selected", "field": "map_version",
     "baseline": 42, "value": 41, "record": 3}
  ],
  "missing_steps": ["db.pool.acquire", "payload.parsed", "price.computed"],
  "unexpected_steps": []
}
```

- `changed` lists fields whose value was the same in every sampled successful
  execution, and is different here. Values that vary between successful runs — ids,
  counters, timestamps — are noticed and never compared.
- `missing_steps` are events the successful executions emitted that this one did not
  reach; `unexpected_steps`, events they never emitted.

On the [evidence benchmark](../explanation/evidence.md) it names the field that reveals
the cause in 8 of 8 faults, among 1.2 flagged fields on average.

It compares names and values for equality and nothing else — it does not know what a
field means. With only a few samples (`runs`), a value can be the same by chance and be
flagged when it differs; weigh `changed` by `runs`. Turn it off with `baseline=False`.

## Integrity

Every incident document ends with an `integrity` section: a SHA-256 of the rest of the
document, which shows it has not been damaged or edited since it was written. With a key
it is an HMAC instead, which also shows who wrote it:

```python
IncidentDirectory("incidents", key=secret, key_id="prod-2026-11")
```

or `OBSLOG_INCIDENT_KEY`. Check documents with `python -m obslog verify` (see
[Working with stored logs](stored-logs.md)) or `obslog.diagnostics.verify_incident`.

## Redaction

The recorder does not redact; it does not need to. Processors run in front of it, so
everything it retains, releases, or writes into an incident is already redacted
(`NFR-SEC-002`) — including secrets inside exception messages and tracebacks. An
incident is meant to leave the process: read the [Redaction guide](redaction.md) for
what `Redact` recognizes and what it cannot.

## Evidence on demand

For unhandled exceptions and stop signals, `obslog.install_hooks()` is usually all you
need: it records them, and the recorder triggers on that record like any other (see the
[Production checklist](production.md)).

`snapshot()` returns what is retained as an incident, without a trigger — for a "report
a problem" action, a health endpoint, or a hook of your own. It is returned, not
delivered:

```python
import sys

incidents = IncidentDirectory("incidents")


def on_crash(exc_type, exc, traceback):
    evidence = recorder.snapshot(reason="unhandled-exception")
    if evidence is not None:
        incidents(evidence)
    sys.__excepthook__(exc_type, exc, traceback)


sys.excepthook = on_crash
```

`recorder.snapshot(execution_id)` covers one execution tree; with no argument it covers
the most recent records of every tree.

## What it costs

The recorder trades CPU for volume: a retained record is never serialized or written,
but it is still built. On a workload of 2,000 requests with 20 `DEBUG` and 3 `INFO`
records each, 2% failing (CPython 3.13, one machine):

| Configuration | Bytes shipped | CPU per request | Detail when it fails |
|---|---:|---:|---|
| `DEBUG` always on | 22.5 MB | 321 µs | yes |
| `INFO` only | 3.9 MB | 82 µs | no |
| Flight recorder | 4.3 MB | 233 µs | yes |

That is 81% less volume than always-on `DEBUG`, with the detail kept for every failure —
at 27% less CPU than always-on `DEBUG`, and about 2.8 times the CPU of `INFO`-only
logging: roughly 7 µs for each record that is retained instead of skipped. If CPU is
your constraint, capture at `INFO` and keep the incidents. Measure on your own workload
with `pytest tests/benchmarks -m benchmark`.

Three things to know:

- **Scope executions to units of work.** One execution for the life of a process is one
  tree: a single ring of evidence, all made verbose by one failure.
- **An `operation()` root settles at once; a `context()` root waits for `linger`.** A
  tree rooted by `obslog.context(execution_id=...)` has no completion record to mark its
  end. For web requests, `ASGICorrelationMiddleware(app, access_log=True)` makes each
  request a root operation.
- **Ambient context does not cross into `ThreadPoolExecutor` workers by itself.** Submit
  work as `executor.submit(obslog.propagate(fn), …)`, or the worker's records form a
  tree of their own.

## Across services

When a request fails in a service you call, the incident is over there and your own
trail is over here. Name the incident in the response, and link it on your side:

```python
# the service you call
app.add_middleware(ASGICorrelationMiddleware, incident_header="x-obslog-incident")

# your side, with any HTTP client
from obslog.integrations import downstream_incident

response = client.post(url, json=order)
downstream_incident(response.headers, service="inventory")
```

`downstream_incident` logs `downstream.incident` with the other side's id, at `ERROR` by
default, so your recorder captures your own trail too: two incidents, joined by that id.
For other kinds of work — a job and its queue, say — `watch_incidents()` gives you the
ids of the incidents a block of code raised.

## After the fact

The same analysis runs on logs that were already written — a file, a container's log,
an export from a log store:

```bash
python -m obslog incidents app.jsonl -o incidents/
```

See [Working with stored logs](stored-logs.md). An offline incident holds what was
stored; the `DEBUG` detail of a failed execution is only there if a live recorder
released it.
