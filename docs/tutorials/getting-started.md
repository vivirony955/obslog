# Getting started

Ten minutes, start to finish: emit structured evidence, correlate it, capture the
detail of a failure, and read it back.

## 1. Install

```bash
pip install "git+https://github.com/vivirony955/obslog"
```

Python 3.9 or later; no dependencies.

## 2. Emit an event

An event is a **stable, dotted name** plus structured fields — not a format string.

```python
import obslog

log = obslog.get_logger(__name__)
log.info("order.completed", order_id=7, duration_ms=12)
```

With no configuration, obslog writes a human-readable line to stderr on a terminal and
deterministic JSON when the output is piped.

## 3. Attach context

`bind()` returns a new logger with fixed fields; `context()` sets ambient correlation
that flows across calls and `async` boundaries.

```python
log = log.bind(component="checkout")

with obslog.context(request_id="req-42"):
    log.info("order.received", order_id=7)  # carries request_id
```

## 4. Scope a unit of work

`operation()` records duration, links a nested scope to its parent, and captures an
exception as structured evidence. Use one for each request, job or item, and for the
steps inside it — that is how obslog knows which records belong together.

```python
with log.operation("handle_order", order_id=7):
    with log.operation("charge", phase="authorize") as op:
        op.set(amount=100)
        charge()  # on error: an ERROR record with the exception and the duration
```

## 5. Report failures as evidence

```python
try:
    charge()
except TimeoutError as exc:
    log.error("order.failed", error=exc, error_code="GATEWAY_TIMEOUT", order_id=7)
```

`error_code` is a stable identifier a consumer can group and route by; the exception is
captured as a structured `error` object.

## 6. Keep the detail for what fails

Save this as `shop.py`. It processes two orders and logs `DEBUG` detail for both.

```python
import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import File

recorder = FlightRecorder(File("shop.jsonl"), on_incident=IncidentDirectory("incidents"))
obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["card"])])
log = obslog.get_logger("shop")


def handle_order(order_id: int, amount: int) -> None:
    with log.operation("handle_order", order_id=order_id):
        log.debug("cart.loaded", items=3, total=amount)
        try:
            with log.operation("charge"):
                log.debug("gateway.request", card="4111-1111-1111-1111")
                if amount > 1000:
                    raise TimeoutError("gateway did not answer")
        except TimeoutError as exc:
            log.error("order.failed", error=exc, error_code="GATEWAY_TIMEOUT")


handle_order(1, amount=40)
handle_order(2, amount=5000)
obslog.shutdown()
```

```bash
python shop.py
```

Look at what happened:

- `shop.jsonl` has the `DEBUG` records of order 2 and none of order 1. The provider
  built and retained both; only the failed execution's were shipped.
- `incidents/` has one JSON document: everything about order 2, the card number masked.

## 7. Read it back

```bash
python -m obslog summary shop.jsonl
python -m obslog incidents shop.jsonl
```

`summary` shows what the log contains and which executions failed. `incidents` rebuilds
the incident from the stored lines — the same analysis, after the fact, on any machine.

## 8. Test it

```python
from obslog.testing import capture


def test_emits_completion():
    with capture() as records:
        obslog.get_logger("t").info("order.completed", order_id=7)
    assert records[0].event == "order.completed"
    assert records[0].metadata == {"order_id": 7}
```

## Next steps

- [Flight recorder](../guides/flight-recorder.md) — triggers, limits, what it costs.
- [Configuration](../guides/configuration.md) — files, environment variables, sinks.
- [Production checklist](../guides/production.md) — what to decide before you deploy.
- [Where obslog fits](../explanation/use-cases.md) — recipes for services, edge
  devices, batch jobs, CI and AI-assisted triage.
