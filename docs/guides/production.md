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

## 4. Flush on the way out

Buffered batches and open incidents are delivered by `flush()`; `shutdown()` also
closes files and connections. Call one where the process can stop without a clean exit:

```python
import atexit
import signal
import sys

atexit.register(obslog.shutdown)  # normal exit
signal.signal(signal.SIGTERM, lambda *_: (obslog.shutdown(), sys.exit(0)))  # containers
```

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

`provider.stats()["sink_errors"]` and `recorder.stats()` are there to export to your
metrics — `dropped`, `suppressed` and `handler_errors` are the ones to alert on.

## 6. Carry context across threads

`asyncio` tasks inherit the ambient context. Threads do not: a job handed to a thread
pool starts with an empty context, and its records fall out of the execution tree.
Wrap the callable where you submit it:

```python
executor.submit(obslog.propagate(resize), image)
```

## 7. Connect it to what you already run

- **OpenTelemetry tracing:** add `OTelTraceContext()` to the processors so records and
  incidents carry the active trace id; use `OTelExporter` to send records to your OTel
  log pipeline. See [Plugins & Integrations](plugins.md).
- **The standard library `logging`:** `logging.getLogger().addHandler(ObslogHandler())`
  brings your dependencies' logs into the same execution trees and incidents.
- **A log collector:** write JSON lines to stdout or to a rotating file
  (`sink: file`); `root_execution` gives the store one key per unit of work.

## 8. Bound everything

| Bound | Option | Default |
|---|---|---|
| Records retained in memory | `FlightRecorder(max_records=…)` | 10,000 (about 10 MB) |
| Records in one incident | `max_incident_records` | 500 |
| Incident files on disk | `IncidentDirectory(max_files=…)` | 200 |
| Log file size | `File(max_bytes=…, backups=…)` | unbounded unless set |
| Incidents per fingerprint | `dedup_interval` | one per 60 s |
| Incidents overall | `max_incidents_per_minute` | 30 |

On a constrained device, set `max_records` and `max_bytes` explicitly.

## 9. Know where to look afterwards

```bash
python -m obslog summary app.jsonl                 # what failed
python -m obslog incidents app.jsonl -o incidents/ # evidence for each failure
```

See [Working with stored logs](stored-logs.md).

## 10. Before you rely on it

- Pin the version: obslog is pre-1.0 and the public API may still change.
- Run `python -m obslog validate` on a sample of your output in CI.
- Trigger a failure in staging and read the incident. If it does not contain what you
  would need, the fix is usually a missing `operation()` scope or a missing field.
