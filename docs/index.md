# obslog

**Evidence for the failures you need to explain — without shipping every detail of the
executions that went fine.**

obslog is a structured-logging SDK for Python with a flight recorder inside. It keeps
the detailed records of each unit of work in bounded memory. When one fails, it
releases that detail to your log stream and writes one self-contained, redacted
document about it — small enough to hand to an AI agent, complete enough to find the
cause.

It has no runtime dependencies, needs no backend, and never calls a model.

## The problem

The records that explain a failure are the detailed ones — `DEBUG`: inputs,
intermediate values, each step. They are also the ones production switches off, because
shipping them all the time costs too much. So when something fails, what would explain
it was never emitted.

## What obslog does about it

```python
import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import Stream

recorder = FlightRecorder(Stream(), on_incident=IncidentDirectory("incidents"))
obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["password"])])

log = obslog.get_logger(__name__)

with log.operation("handle_order", order_id=7):
    log.debug("cart.loaded", items=3)  # retained; shipped only if this order fails
    charge()
```

- Orders that succeed ship what they ship today.
- An order that fails ships its full `DEBUG` trail, ahead of the error — and an
  incident document appears in `incidents/`.

And for logs you already have:

```bash
python -m obslog incidents app.jsonl -o incidents/
```

## What you get

- **Detail when it fails, not all the time.** On a debug-heavy workload: 81% less
  volume than always-on `DEBUG`, with the full trail kept for every failure.
- **One document per failure.** Each record once, an outline of the execution tree, the
  failing path, the stable error codes, and an honest count of anything missing. In the
  [evidence benchmark](explanation/evidence.md) it held the record that reveals the
  cause in 8 of 8 cases, at about a fiftieth of the size of the `DEBUG` log.
- **Safe to hand over.** Redaction runs before anything is retained, and covers secrets
  inside exception messages and tracebacks.
- **Works where there is no backend.** A bounded directory of files on an edge device,
  an appliance, a batch host or a CI runner.
- **Works with what you run.** Reads OpenTelemetry's trace context, exports to
  OpenTelemetry, bridges the standard library `logging`, writes plain JSON lines.
- **A contract, not a convention.** A published, versioned schema the output is tested
  against; deterministic serialization; stable error codes as join keys.
- **Fast enough to leave on.** About 0.3 µs for a disabled call and 3–4 µs for an
  enabled one.

## Install

obslog is not on PyPI yet. Install it from the repository:

```bash
pip install "git+https://github.com/vivirony955/obslog"

# with an extra: yaml (YAML configuration) or otel (OpenTelemetry)
pip install "obslog-sdk[otel] @ git+https://github.com/vivirony955/obslog"
```

Python 3.9 or later. No runtime dependencies. Once it is published,
`pip install obslog-sdk` and `pip install "obslog-sdk[otel]"` — the commands the guides use —
do the same.

## Where to next

- New here? [Getting started](tutorials/getting-started.md).
- Going to production? The [Flight recorder guide](guides/flight-recorder.md) and the
  [Production checklist](guides/production.md).
- Have logs already? [Working with stored logs](guides/stored-logs.md).
- Wondering whether it suits you? [Where obslog fits](explanation/use-cases.md) and
  [obslog and other tools](explanation/comparison.md).
- Curious how it works? [Architecture](explanation/architecture.md) and
  [AI diagnostics](explanation/ai-diagnostics.md).

The authoritative specification is `PRODUCT.md` in the repository root; every feature
traces back to a requirement there.
