# obslog

[![CI](https://github.com/vivirony955/obslog/actions/workflows/ci.yml/badge.svg)](https://github.com/vivirony955/obslog/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Checked with mypy](https://img.shields.io/badge/mypy-strict-2a6db2.svg)](https://mypy-lang.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)

**Evidence for the failures you need to explain — without shipping every detail of the
executions that went fine.**

obslog is a structured-logging SDK for Python with a flight recorder inside. It keeps
the detailed records of each unit of work in bounded memory. When one fails, it
releases that detail to your log stream and writes one self-contained, redacted
document about it — small enough to hand to an AI agent, complete enough to find the
cause. No runtime dependencies, no backend required, and it never calls a model.

## The problem

The records that explain a failure are the detailed ones: inputs, intermediate values,
each step. Those are the records production switches off, because shipping them all
the time costs too much. So when something fails, what would explain it was never
emitted — and what was emitted is mostly about other requests.

## What it looks like

```python
import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import Stream

recorder = FlightRecorder(Stream(), on_incident=IncidentDirectory("incidents"))
obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["password", "card"])])

log = obslog.get_logger(__name__)

with log.operation("handle_order", order_id=7):
    log.debug("cart.loaded", items=3)  # retained; shipped only if this order fails
    charge()
```

An order that succeeds ships what it ships today. An order that fails ships its full
`DEBUG` trail ahead of the error, and an incident document appears in `incidents/`:
every record of that order once, an outline of what ran and what was still running,
the failing path, its error codes, and a count of anything a limit dropped.

A service that loads its configuration with `obslog.configure_from_env()` can have it
switched on from outside, with no code change:

```bash
OBSLOG_CAPTURE_LEVEL=DEBUG OBSLOG_INCIDENT_DIR=incidents python app.py
```

And on logs you already have:

```bash
python -m obslog summary app.jsonl                  # what failed
python -m obslog incidents app.jsonl -o incidents/  # one document per failure
kubectl logs deploy/checkout | python -m obslog incidents --json | your-agent
```

## Does it help?

Eight faults were injected into a simulated service, each visible only as an odd value
in a `DEBUG` record logged well before a generic exception. Where does the record that
reveals the cause end up? ([method and caveats](docs/explanation/evidence.md))

| Evidence handed over | Cause is in it | Size (≈ tokens) | About the failure |
|---|---:|---:|---:|
| `INFO` logs — what production usually has | 0 / 8 | 27,771 | 2% |
| `DEBUG` logs — if it were always on | 8 / 8 | 66,620 | 2% |
| **obslog incident** | **8 / 8** | **1,461** | **100%** |

The incident also says what differs from the requests that succeeded: for 8 of 8
faults, its `baseline` section names the very field that reveals the cause.

The faults were chosen to be invisible at `INFO`; that is the case obslog is for. This
measures the evidence, not an agent — the benchmark is deterministic, needs no model,
and is asserted in CI. Run it: `python evals/evidence.py`.

What it costs, on a debug-heavy workload (20 `DEBUG` and 3 `INFO` records per request,
2% of requests failing):

| | Bytes shipped | CPU per request | Detail when it fails |
|---|---:|---:|---|
| `DEBUG` always on | 22.5 MB | 321 µs | yes |
| `INFO` only | 3.9 MB | 82 µs | no |
| **Flight recorder** | **4.3 MB** | **233 µs** | **yes** |

81% less volume than always-on `DEBUG`. It is not free: retained records are still
built, so it costs more CPU than `INFO`-only logging.
([Performance guide](docs/guides/performance.md))

## What is in the box

- **Structured logging** — events are stable dotted names plus typed fields; immutable
  bound context; ambient correlation across `async` boundaries; operation scopes with
  duration, parent links and error capture.
- **A flight recorder** — bounded memory, triggers on errors or on anything you can
  express about a record (a slow operation, say), storm-safe: coalesced, de-duplicated,
  rate limited, and honest about what it dropped.
- **Incident documents** — a published schema; delivered the moment a failure is seen
  (so they survive a crash) and again once the execution has finished; what differs
  from the successful runs; sealed with a digest or an HMAC (`obslog verify`).
- **A black box that survives a kill** — a memory-mapped crash ring and
  `obslog recover`, for `SIGKILL`, the OOM killer and native crashes.
- **Evidence you can test** — drills fail every scope in turn and tell CI which
  incident would lack a field you need.
- **Production hardening** — memory bounded in bytes, incident delivery off the request
  thread, safe across `fork()` (gunicorn, uWSGI), and hooks that record uncaught
  exceptions and deliver what is buffered on `SIGTERM`.
- **Redaction that covers where secrets escape** — by key, inside exception messages
  and tracebacks, and by pattern, before anything is retained or written.
- **Tools for stored logs** — `python -m obslog` builds incidents from JSON lines after
  the fact, summarizes a log, and validates another producer's output.
- **A contract** — a versioned Record schema the output is tested against;
  deterministic, always-valid JSON; stable `error_code`s as join keys.
- **Production plumbing** — a rotating file sink, batching, `flush`/`shutdown`, a
  bounded failure policy, configuration by file or environment.
- **Good neighbours** — reads OpenTelemetry's trace context and exports to it; bridges
  the standard library `logging` both ways; ASGI middleware for FastAPI and Starlette.
- **Speed** — about 0.3 µs for a disabled call, 3–4 µs for an enabled one.

## How it compares

obslog is not a replacement for most of these. It does one thing they do not.

| If you need… | Use |
|---|---|
| The largest ecosystem and no new dependency | the standard library `logging` |
| Structured logging you shape yourself | structlog |
| The most pleasant logging for a small app | loguru |
| Distributed traces, metrics, a standard protocol | OpenTelemetry |
| Alerting, grouping and a UI for errors | Sentry or another error tracker |
| Storage, search and dashboards | an observability platform |
| **The evidence for one failure, complete and small, on any host** | **obslog** |

Most systems want a row from the top and the last one, and obslog is built to sit
beside them. [The full comparison](docs/explanation/comparison.md) says where each is
the better choice.

## Where it fits

- **Services behind an observability platform** — ship less, explain more.
- **Edge devices, gateways, on-premise appliances** — a bounded black box on disk, no
  network, nothing to install.
- **Batch jobs and data pipelines** — one document per failed item.
- **CI** — evidence per failed test, as a build artifact.
- **AI-assisted triage** — incidents instead of logs as the agent's input.
- **Restricted environments** — standard library only, no network I/O, redaction first.

[Recipes for each](docs/explanation/use-cases.md).

## Install

obslog is not on PyPI yet. Install it from the repository:

```bash
pip install "git+https://github.com/vivirony955/obslog"

# with an extra: yaml (YAML configuration) or otel (OpenTelemetry)
pip install "obslog-sdk[otel] @ git+https://github.com/vivirony955/obslog"
```

Python 3.9 or later. Once it is published, `pip install obslog-sdk` and
`pip install "obslog-sdk[otel]"` do the same. Then: [Getting started](docs/tutorials/getting-started.md), or run
`python examples/flight_recorder.py`.

## What it is not

- Not a tracing system. Use OpenTelemetry for spans across services; obslog reads its
  context.
- Not a backend. No storage, search, dashboards or alerting.
- Not Python-independent. The schema is language-neutral; the SDK is Python.
- Not tamper-evident. Records are immutable and deterministic, not signed.
- Pre-1.0. The public API may still change; pin your version.

## Documentation

| | |
|---|---|
| [Getting started](docs/tutorials/getting-started.md) | Ten minutes, start to finish. |
| [Flight recorder](docs/guides/flight-recorder.md) | Triggers, limits, incidents, baselines, costs. |
| [Crash ring](docs/guides/crash-ring.md) | Evidence that survives a kill. |
| [Evidence drills](docs/guides/evidence-drills.md) | Test that your incidents hold what you need. |
| [Working with stored logs](docs/guides/stored-logs.md) | The command line and the reader. |
| [Redaction](docs/guides/redaction.md) | What is masked, and what cannot be. |
| [Production checklist](docs/guides/production.md) | What to decide before you deploy. |
| [Configuration](docs/guides/configuration.md) | Files, environment, every option. |
| [Plugins & integrations](docs/guides/plugins.md) | OpenTelemetry, ASGI, `logging`, your own sinks. |
| [`PRODUCT.md`](PRODUCT.md) | The specification everything traces back to. |
| [`docs/adr/`](docs/adr/) | Why it is built the way it is. |

The site is built with MkDocs: `pip install -e ".[docs]" && mkdocs serve`.

## Project

| Path | Purpose |
|---|---|
| [`src/obslog/`](src/obslog/) | The SDK. |
| [`schemas/`](schemas/) | Published JSON Schemas: Record, diagnostic bundle, incident. |
| [`examples/`](examples/) | Runnable examples. |
| [`evals/`](evals/) | The evidence benchmark. |
| [`tests/`](tests/) | Unit, property, schema-conformance and benchmark tests. |

Contributions are welcome — start with [`AGENTS.md`](AGENTS.md) and
[`CONTRIBUTING.md`](CONTRIBUTING.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
