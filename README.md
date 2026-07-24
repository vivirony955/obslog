# obslog

[![CI](https://github.com/vivirony955/obslog/actions/workflows/ci.yml/badge.svg)](https://github.com/vivirony955/obslog/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Checked with mypy](https://img.shields.io/badge/mypy-strict-2a6db2.svg)](https://mypy-lang.org/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)

**AI-native, domain-agnostic observability SDK for Python.** Structured logging is
its first capability; the architecture extends to tracing, metrics, audit, and
diagnostics without breaking changes.

Traditional logging answers *"what happened?"*. obslog is built so its output also
answers *"why did it happen, what evidence exists, and how can an external AI agent
reconstruct the root cause?"* — by emitting **stable, machine-readable, correlated
evidence** instead of prose. obslog never calls an LLM; it produces the deterministic
evidence an LLM (or a human) consumes.

> **Status: feature-complete for 1.0 (M0–M6 delivered).** Structured logging,
> configuration, processors, AI-native diagnostics, performance, and plugins are
> implemented and tested; docs and release automation are in place. The authoritative
> specification is [`PRODUCT.md`](PRODUCT.md) — everything in this repo traces back to
> it. Full docs are built with MkDocs (`docs/`, `mkdocs serve`).

## Why obslog

- **Evidence, not narrative** — events are stable dotted names + structured fields,
  not format strings.
- **Deterministic & machine-readable** — a published, versioned
  [Record JSON Schema](schemas/obslog.record.schema.json) is the contract for AI and
  test consumers.
- **Correlated by default** — `execution_id` / `trace_id` / `parent_execution` flow
  across calls and `async` boundaries via `contextvars`, forming causal trees.
- **Domain-agnostic** — the SDK carries and structures metadata; it never interprets
  business semantics.
- **Zero required dependencies** — the core is stdlib-only; integrations are optional.
- **Library-safe** — no mandatory global logger; isolated providers are first-class.

## Usage (see `PRODUCT.md` §10 and the [docs](docs/index.md))

```python
import obslog

log = obslog.get_logger(__name__)
log.info("order.completed", order_id=oid, duration_ms=12)
log.error("db.query.failed", error=exc, error_code="DB_TIMEOUT", query_id=qid)

log = log.bind(component="checkout", request_id=rid)      # immutable bound context

with obslog.context(execution_id=obslog.new_id(), trace_id=tid):
    handle_request()                                     # correlation flows automatically

with log.operation("charge_card", phase="payment") as op:
    op.set(amount=100)                                   # auto duration + error capture
```

## Project map

| Path | Purpose |
|---|---|
| [`PRODUCT.md`](PRODUCT.md) | The source-of-truth specification (RFC). |
| [`docs/adr/`](docs/adr/) | Architecture Decision Records. |
| [`schemas/`](schemas/) | Published Record JSON Schema (the data contract). |
| [`src/obslog/`](src/obslog/) | SDK package (facade + back-end, by milestone). |
| [`tests/`](tests/) | Unit, integration, property, and benchmark tests. |

## License

Apache-2.0. See [LICENSE](LICENSE).
