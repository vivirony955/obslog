# Plugin & Integration Guide

obslog is extended through small, duck-typed protocols — no base classes, no
inheritance (PRODUCT.md §14, `EXT-001`). Anything that satisfies a protocol can be
dropped into the pipeline; plugins depend only on the public API and never require a
core change (`EXT-003`).

## Extension points

| Protocol | Contract | Used for |
|---|---|---|
| `Sink` | `emit(record)` | any output target |
| `Processor` | `process(record) -> Record \| None` | enrich / redact / sample (returning `None` drops) |
| `Formatter` | `format(record) -> str` | serialization at a sink's edge |
| `Exporter` | `emit(record)` + `shutdown()` | delivery to external systems |
| `ContextExtractor` | `extract() -> Mapping` | pull correlation from a framework |
| `Clock` / `IdGenerator` | time / id | deterministic testing, custom ids |

Implement one by structural typing:

```python
class CountingSink:
    def __init__(self) -> None:
        self.count = 0

    def emit(self, record) -> None:  # matches the Sink protocol
        self.count += 1


obslog.configure(sinks=[CountingSink()])
```

A sink may also offer any of these, discovered by capability rather than required:

| Method | Called |
|---|---|
| `flush()` | by `obslog.flush()`, and when the provider's sinks are replaced |
| `close()` or `shutdown()` | by `obslog.shutdown()` |
| `emit_batch(records)` | by `Batching`, instead of one `emit` per record |

A sink that raises never reaches the application: the failure is isolated, the other
sinks still receive the record, and it is reported through the provider's failure
policy (`NFR-MAINT-006`).

## Discovery via entry points (`EXT-004`)

Third-party packages advertise components through entry points; obslog discovers them
by group:

```toml
# in a plugin's pyproject.toml
[project.entry-points."obslog.sinks"]
loki = "obslog_loki:LokiSink"
```

```python
from obslog.plugins import discover, Registry

sinks = discover("obslog.sinks")  # {"loki": <class LokiSink>}
registry = Registry(group="obslog.sinks")
registry.load_entry_points()
```

## Built-in integrations

### The standard library `logging`

Dependency-free, in `obslog.integrations`:

```python
from obslog.integrations import LoggingSink, ObslogHandler

logging.getLogger().addHandler(ObslogHandler())  # logging -> obslog
obslog.configure(sinks=[LoggingSink()])  # obslog -> logging
```

`ObslogHandler` is the one most applications want: records logged by your dependencies
through `logging` become obslog records inside the current execution, so they are
retained by the flight recorder and appear in incidents. Do not wire both directions
between the same loggers.

### ASGI (FastAPI, Starlette, …)

Dependency-free; it speaks the ASGI protocol directly (`EXT-009`):

```python
from obslog.integrations import ASGICorrelationMiddleware

app.add_middleware(ASGICorrelationMiddleware, access_log=True)
```

For every HTTP request it binds:

- a `request_id` — taken from `x-request-id`, or generated;
- a `trace_id` — from a W3C `traceparent` header, else from `x-trace-id`;
- an execution, so everything logged during the request is one execution tree.

Identifiers taken from headers are untrusted and end up on every record, so they are
stripped of whitespace and control characters and capped at 128 characters.

With `access_log=True` the request becomes an `http.request` operation: one record per
request carrying `method`, `path`, `status` and the duration — an `ERROR` when the
application raises. That gives the request an explicit end, which lets a flight-recorder
incident settle as soon as the request finishes. It is opt-in because it adds a record
per request.

With `incident_header="x-obslog-incident"`, a response whose request raised a
flight-recorder incident names it in that header, and a caller can link its own evidence
to it with `obslog.integrations.downstream_incident(response.headers)` — see
[Across services](flight-recorder.md#across-services). Off by default.

### OpenTelemetry

`pip install "obslog-sdk[otel]"` (`EXT-008`). obslog does not create spans or propagate
context between services — that is OpenTelemetry's job. It reads the trace context
OpenTelemetry established and hands its records back correlated:

```python
from obslog.integrations.opentelemetry import OTelExporter, OTelTraceContext

obslog.configure(
    processors=[OTelTraceContext()],  # stamp records with the active span's ids
    sinks=[OTelExporter()],  # export them under that trace
)
```

- **`OTelTraceContext`** is a processor: a record with no `trace_id` gets the trace and
  span ids of the span active where it was logged. Incidents then carry the trace id
  too. It must run on the logging thread, so put it in `processors`, not behind a
  `Batching` sink.
- **`OTelExporter`** is a sink: a record whose `trace_id` is a W3C trace id (32 hex
  digits) is exported under that trace, with its `span_id` when that is 16 hex digits.
  A record with no usable ids is left to the OpenTelemetry SDK, which attaches the
  active span. Severity numbers are already OpenTelemetry's, and the event name is
  exported as the log record's event name.

OpenTelemetry's logs signal is still in development for Python and its `LogRecord`
constructor has changed between releases; the exporter passes only what the installed
version accepts. Pin your OpenTelemetry version.

### Files

`obslog.sinks.File` writes JSON lines to a file and rotates it by size, for hosts with
no log collector:

```python
from obslog.sinks import File

obslog.configure(sinks=[File("/var/log/app/app.jsonl", max_bytes=10_000_000, backups=5)])
```

Every record is flushed as it is written. Wrap it in `Batching` to trade that for
throughput. Read the files back with [`python -m obslog`](stored-logs.md).

### Threads

`asyncio` tasks inherit the ambient context; threads do not. Hand work to a thread pool
through `obslog.propagate` and it runs inside the submitter's execution (`CTX-007`):

```python
executor.submit(obslog.propagate(resize), image)
```
