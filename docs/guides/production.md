# Production Checklist

What to decide before obslog runs in production. Each item is short; the links go to
the detail.

## 1. Scope your units of work

Everything obslog does well depends on knowing which records belong together.

- Wrap each request, job, message or item in **one root `operation()`** (or use the
  ASGI middleware with `access_log=True`). A root operation has an explicit end, so an
  incident is complete the moment the unit of work finishes.
- Use `operation()` for the steps inside it. Nesting builds the execution tree.
- Do not make the life of a process one execution: every record would be one tree.

```python
with log.operation("handle_order", order_id=order.id):
    with log.operation("charge"):
        ...
```

## 2. Decide what is shipped and what is retained

| You want | Configure |
|---|---|
| What you ship today, plus an incident file per failure | `incident_dir` |
| The above, plus full `DEBUG` detail for failed executions | `capture_level: DEBUG` |
| Only the stream, unchanged | neither |

Capturing `DEBUG` costs CPU even when nothing is shipped: the records are still built
(about 2 µs each). Measure on your workload — see
[What it costs](flight-recorder.md#what-it-costs).

## 3. Redact before anything leaves

```yaml
redact: [password, token, authorization, cookie, secret]
redact_secrets: true
```

Redaction runs before records are retained, written or exported, and covers exception
messages and tracebacks. Know its limits: [Redaction guide](redaction.md).

## 4. Install the process hooks

A container is stopped with `SIGTERM`, whose default action ends Python without running
`atexit`: whatever a `Batching` sink or an open incident holds is lost. And an exception
nobody caught leaves no record of itself. One call closes both:

```python
obslog.configure(...)
obslog.install_hooks()
```

It records an uncaught exception (in the program or in a thread) and, on `SIGTERM`,
records the signal and shuts the provider down — then lets the signal end the process
as it would have, with the same exit status. It is never installed for you.

In a serverless function, call `obslog.flush()` at the end of each invocation: the
runtime may freeze the process before a background flush runs.

## 5. Decide what happens when a sink fails

A failing sink never raises into your code, and one sink failing never keeps a record
from the others. By default the first failure prints one line to stderr, then at most
one line every five seconds with a count of the rest.

To count failures or alert on them, supply a callback instead:

```python
def on_error(sink, exc, record):
    metrics.increment("obslog.sink_errors", tags=[type(sink).__name__])


obslog.configure(sinks=[...], on_error=on_error)
```

`provider.stats()["sink_errors"]`, `recorder.stats()` and `Batching.stats()` are
there to export to your metrics — `dropped`, `suppressed`, `undelivered` and
`handler_errors` are the ones to alert on.

## 6. Pre-fork servers (gunicorn, uWSGI)

Configure obslog where you like — before or after the fork. In each worker the SDK
starts over: its own locks, buffers and background threads, none of the master's
retained records, and `process.pid` naming the worker, so stored logs keep the workers
apart. Give each worker its own log file with `{pid}` in the path:

```yaml
sink: file
path: /var/log/checkout/app-{pid}.jsonl
max_bytes: 10000000
```

Workers may share one `incident_dir`; it stays within `max_files` give or take a few.

## 7. Carry context across threads

`asyncio` tasks inherit the ambient context. Threads do not: a job handed to a thread
pool starts with an empty context, and its records fall out of the execution tree.
Wrap the callable where you submit it:

```python
executor.submit(obslog.propagate(resize), image)
```

## 8. Connect it to what you already run

- **OpenTelemetry tracing:** add `OTelTraceContext()` to the processors so records and
  incidents carry the active trace id; use `OTelExporter` to send records to your OTel
  log pipeline. See [Plugins & Integrations](plugins.md).
- **The standard library `logging`:** `logging.getLogger().addHandler(ObslogHandler())`
  brings your dependencies' logs into the same execution trees and incidents.
- **A log collector:** write JSON lines to stdout or to a rotating file
  (`sink: file`); `root_execution` gives the store one key per unit of work.

## 9. Bound everything

| Bound | Option | Default |
|---|---|---|
| Records retained in memory | `FlightRecorder(max_records=…)` | 10,000 |
| Memory retained, estimated | `FlightRecorder(max_bytes=…)` | 32 MB |
| Incidents waiting for the delivery thread | `delivery="background"` | 256 |
| Records in one incident | `max_incident_records` | 500 |
| Incident files on disk | `IncidentDirectory(max_files=…)` | 200 |
| Log file size | `File(max_bytes=…, backups=…)` | unbounded unless set |
| Incidents per fingerprint | `dedup_interval` | one per 60 s |
| Incidents overall | `max_incidents_per_minute` | 30 |

On a constrained device, set the recorder's `max_bytes` and the file's `max_bytes`
explicitly.

## 10. Choose where incident handlers run

By default an incident handler runs on the thread that logged the failure, before the
log call returns: the first delivery is on disk even if the process dies a moment later.
The price is that the failing request waits for the handler. Where that matters more —
a slow handler, a busy event loop — run them on the recorder's own thread:

```yaml
incident_delivery: background   # OBSLOG_INCIDENT_DELIVERY=background
```

That thread also settles an incident whose window passes while the process is quiet.

## 11. What survives what

Each row is asserted by `tests/unit/test_failure_modes.py`, most by running and killing
a real child process.

| What happens | What is left |
|---|---|
| The disk fills up | No exception reaches your code; the failure is counted (`stats()["sink_errors"]`) and reported once every few seconds; incidents are still delivered to their handlers. |
| The process is killed right after a failure (`SIGKILL`, the OOM killer) | With inline delivery, the incident file, as of the trigger (`"final": false`), with the `DEBUG` detail before it. |
| The process is killed with no error logged at all | With a [crash ring](crash-ring.md): its newest records; `python -m obslog recover` turns them into a `last-moments` incident showing what was still running. |
| An incident document is edited or damaged after it was written | `python -m obslog verify` reports `mismatch`; with a key, a document that verifies came from you unchanged. |
| The container is stopped (`SIGTERM`) | Without the hooks: nothing that was buffered. With `install_hooks()`: every buffered record, a `process.signal` record, and the incidents; the exit status is the signal's. |
| An exception nobody caught | With `install_hooks()`: a `CRITICAL` `unhandled.exception` record with the traceback; the usual traceback on stderr. |
| 32 threads logging and failing at once | Every bound holds; no record is shipped twice; every incident is delivered, or counted as `undelivered`. |

## 12. Know where to look afterwards

```bash
python -m obslog summary app.jsonl                 # what failed
python -m obslog incidents app.jsonl -o incidents/ # evidence for each failure
```

See [Working with stored logs](stored-logs.md).

## 13. Before you rely on it

- Pin the version: obslog is pre-1.0 and the public API may still change.
- Run `python -m obslog validate` on a sample of your output in CI.
- Trigger a failure in staging and read the incident. If it does not contain what you
  would need, the fix is usually a missing `operation()` scope or a missing field.
- Better: make that a test. An [evidence drill](evidence-drills.md) fails every scope
  in turn and fails CI when an incident would lack a field you need.
- Where kills are the failures that matter (memory-hungry batch jobs, native
  extensions), add a [crash ring](crash-ring.md).
- Where incidents are kept for audit, set `OBSLOG_INCIDENT_KEY` and check them with
  `python -m obslog verify --require-key`.
