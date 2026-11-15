# obslog and other tools

obslog is not a replacement for most of the tools on this page. It does one thing they
do not: it keeps the detailed evidence of an execution in memory and, when that
execution fails, hands you that evidence as one bounded, redacted document — without
the detail ever having been shipped for the executions that went fine.

This page says where each tool is the better choice, what obslog adds, and how to use
them together. It describes the tools as of November 2026; corrections are welcome.

## The short version

| If you need… | Use |
|---|---|
| A log library with the largest ecosystem and no new dependency | the standard library `logging` |
| Flexible structured logging you shape yourself | structlog |
| The most pleasant logging for a script or a small app | loguru |
| Distributed traces, metrics, and a vendor-neutral wire format | OpenTelemetry |
| Error tracking with alerting, grouping and a UI | Sentry, or another error tracker |
| Storage, search and dashboards | an observability platform |
| **The evidence for one failure, complete and small enough to hand to an agent — on any host, with or without a backend** | **obslog** |

Most production systems want a row from the top *and* the last one. obslog is built to
sit beside them: it reads OpenTelemetry's trace context, exports to OpenTelemetry,
bridges the standard library in both directions, and writes plain JSON lines any
platform ingests.

## What is different about obslog

| | `logging` | structlog | loguru | Eliot | OpenTelemetry (Python) | Sentry SDK | obslog |
|---|---|---|---|---|---|---|---|
| Structured events | with effort | yes | yes | yes | yes | yes | yes |
| Published, versioned schema the output is tested against | no | no | no | partly | yes (OTLP) | vendor format | yes |
| Parent/child execution tree built in | no | no | no | yes | yes (spans) | yes (spans) | yes |
| Retain detail in memory, release it when an execution fails | global buffer | no | no | no | traces, in the Collector | recent breadcrumbs | per execution tree |
| One self-contained evidence document per failure | no | no | no | no | no | sent to Sentry | yes, an open file |
| Masks secrets inside exception text | no | no | no | no | in the Collector | configurable | yes |
| Builds incidents from logs already stored | no | no | no | renders trees | no | no | yes |
| Runtime dependencies | none | none | minimal | several | several | a few | none |

Notes on the cells that need them:

- **`logging`'s global buffer** is `MemoryHandler`: one buffer for the process, flushed
  when it fills as well as when an error arrives, so it delays volume rather than
  reducing it, and it mixes unrelated requests.
- **OpenTelemetry** decides after the fact for *traces*, in the Collector's
  tail-sampling processor, which groups spans by trace id and needs every span of a
  trace to reach the same Collector. It is a pipeline component, not something the
  Python SDK does in-process for logs. The logs signal in the Python SDK is still
  marked as in development.
- **Sentry** attaches recent breadcrumbs (100 by default, from `INFO` up through its
  logging integration) to an error event and sends it to Sentry. It is the closest idea
  to an incident; the difference is where the evidence goes and what it is scoped to.
- **Eliot** pioneered causal action trees for Python logging and has tools to render
  them. obslog's execution trees are the same idea; what obslog adds is what happens
  when a tree fails.

The same idea exists outside Python: .NET added *log buffering* to
`Microsoft.Extensions.Telemetry` in .NET 9 — a global and a per-request buffer that are
flushed on demand. Python had no equivalent.

## Tool by tool

### The standard library `logging`

**Choose it when** you want no new dependency and every library already speaks it.

**What obslog adds:** events as stable names with typed fields rather than format
strings; correlation and execution trees without filters and adapters; a schema; the
flight recorder.

**Together:** `ObslogHandler` turns every `logging` record — your dependencies'
included — into an obslog record, so they land in the same incidents. `LoggingSink`
goes the other way.

### structlog

**Choose it when** you want to assemble your own logging pipeline. structlog is a
toolkit: an event dictionary passed through processors you pick and order. It is
mature, fast and very flexible.

**What obslog adds:** a fixed, typed, versioned record instead of a dictionary whose
shape is whatever your processors made it — which is what lets a consumer rely on it;
execution trees; the flight recorder and incidents. You give up freedom over the shape
of the output and get a contract in return.

**Together:** they overlap as loggers; pick one for your own code. Either reaches the
other through the standard library bridge.

### loguru

**Choose it when** ergonomics matter most: one import, readable output, exceptions
rendered with variable values.

**What obslog adds:** correlation across a request, a schema, isolated providers for
libraries (loguru has one global logger), the flight recorder.

### Eliot

**Choose it when** you want action trees and a way to render them, and you are happy
with its conventions.

**What obslog adds:** the trigger — detail retained and released on failure — the
incident document, redaction, and no runtime dependencies.

### OpenTelemetry

**Choose it when** you need distributed tracing across services, metrics, and a
standard protocol every backend accepts. That is not something obslog attempts.

**What obslog adds:** OpenTelemetry tells you *which* request failed and where time
went. It does not keep the `DEBUG` detail of that request for you, because nobody ships
`DEBUG`. obslog keeps it in the process and releases it when the request fails.

**Together** — this is the intended setup for a traced service:

```python
from obslog.integrations.opentelemetry import OTelExporter, OTelTraceContext

obslog.configure(
    level="DEBUG",
    processors=[OTelTraceContext(), Redact(["password", "token"])],
    sinks=[FlightRecorder(OTelExporter(), on_incident=IncidentDirectory("incidents"))],
)
```

`OTelTraceContext` stamps each record with the active span's trace and span ids;
`OTelExporter` sends records to your OpenTelemetry log pipeline under that trace. Your
backend shows the released detail on the failing trace, and the incident document
carries the trace id back to it.

### Sentry and other error trackers

**Choose it when** you want to be alerted, see failures grouped, assign them, and track
regressions. obslog does none of that.

**What obslog adds:** the evidence as a document you own — a file on your disk in an
open schema, not an event in a service. It is scoped to the execution tree that failed
rather than to recent activity, it includes detail below the level you ship, and it
needs no account, no network, and no agent on the host.

**Together:** run both. Let the error tracker tell you something is wrong; attach or
link the incident for the evidence, or hand the incident to an agent.

### Observability platforms

Datadog, Grafana, Honeycomb, Elastic, Splunk and the rest store, index, search and
visualize. obslog is not a backend and has no UI (`NG-1`).

**What obslog adds:** a smaller bill and better evidence. With the flight recorder you
ship the level you ship today, plus full detail for the executions that failed. On a
debug-heavy workload that was 81% less volume than always-on `DEBUG` (see the
[Performance guide](../guides/performance.md)).

**Together:** ship obslog's JSON lines, or its OpenTelemetry export, as you ship logs
now. `root_execution` gives you one indexed key per unit of work.

## When obslog is the wrong choice

- **You need distributed tracing.** Use OpenTelemetry; let obslog read its context.
- **Your service is not Python.** The schema is language-neutral and `obslog validate`
  will check another producer's output, but the SDK is Python only.
- **You want alerting, dashboards or search.** Those are a platform's job.
- **CPU is your constraint and your code logs heavily at `DEBUG`.** Retained records
  are still built. Capture at `INFO`, or measure first.
- **You need audit-grade, tamper-evident logs.** obslog's records are immutable in
  memory and deterministic on the wire, but they are not signed or chained.

## Sources

- [Sentry: Python options](https://docs.sentry.io/platforms/python/configuration/options) and
  [logging integration](https://docs.sentry.io/platforms/python/integrations/logging/)
- [OpenTelemetry: tail sampling](https://opentelemetry.io/blog/2022/tail-sampling/) and
  [Python status](https://opentelemetry.io/docs/languages/python/)
- [.NET log buffering](https://learn.microsoft.com/dotnet/core/extensions/log-buffering)
- [Eliot](https://eliot.readthedocs.io/)
