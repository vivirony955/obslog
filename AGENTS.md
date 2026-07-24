# AGENTS.md — working on obslog

Knowledge base for LLMs / AI coding agents (and humans) working in this repository.
Read this first, then `PRODUCT.md` for the authoritative spec. This file is descriptive;
`PRODUCT.md` is normative — if they disagree, `PRODUCT.md` wins.

## What obslog is

`obslog` is an **AI-native, domain-agnostic observability SDK for Python**. Its first
capability is structured logging, but it is architected so tracing, metrics, audit, and
diagnostics can be added without breaking changes. Its output is **stable,
machine-readable, correlated evidence** an external AI agent (or human) can use to
reconstruct execution and localize root causes. Status: feature-complete for 1.0
(milestones M0–M6). Zero required runtime dependencies.

## Non-negotiable rules (the constitution)

1. **Domain-agnostic (`PRIN-002`).** The core must never know about workflows,
   governance, LLMs, prompts, agents, HTTP, databases, or business semantics.
   Applications *provide* metadata; the SDK *carries and structures* it; it must never
   *interpret* it. New application data goes under `metadata`/`tags`, never into the
   reserved Record schema.
2. **Never call an LLM (`PRIN-008`).** The SDK produces evidence an LLM consumes; it must
   not invoke a model or do network I/O unless an app explicitly configures an exporter
   that does.
3. **Source of truth is `PRODUCT.md`.** Every change should trace to a requirement ID
   (e.g. `FR-001`, `NFR-PERF-002`, `SCHEMA-001`). If nothing covers your need, amend
   `PRODUCT.md` first, then implement.
4. **Contracts are frozen.** The public API and the reserved Record schema are expensive
   to change. Changes to a frozen `API-*`/`SCHEMA-*` contract require an ADR in
   `docs/adr/` and must follow SemVer; the Record schema evolves **additively only**
   within schema major version 1.
5. **No hidden global mutable state (`PRIN-007`).** One explicit default provider;
   isolated `Telemetry` providers are always available.

## Repository map

| Path | What lives there |
|---|---|
| `PRODUCT.md` | Normative spec / RFC with requirement IDs. Start here. |
| `docs/adr/` | Architecture Decision Records (`ADR-0001` = the core architecture). |
| `schemas/` | Published JSON Schemas: `obslog.record.schema.json`, `obslog.bundle.schema.json`. |
| `src/obslog/api/` | Stable facade: `Logger`, `Level`, extension `protocols`. Must NOT import concrete sinks/formatters. |
| `src/obslog/core/` | Implementation: `record`, `context` (contextvars), `provider` (Telemetry + default), `clock`, `ids`, `lazy`. |
| `src/obslog/sinks/` | `Stream`, `Memory`, `Null`, `Multi`, `Pipeline`, `Batching`. |
| `src/obslog/formatters/` | `JsonFormatter`, `ConsoleFormatter`; public as `obslog.formats` (`json()`, `console()`). |
| `src/obslog/processors/` | `Redact`, `Sample`, `Enrich` (run inside a `Pipeline` sink). |
| `src/obslog/config/` | `Config` schema, env (`OBSLOG_*`), file loaders (yaml/json). |
| `src/obslog/diagnostics/` | `CodeRegistry`, `CheckCodes`, `hint`, `build_bundle`/`BundleSink`. |
| `src/obslog/integrations/` | stdlib `logging` bridge, ASGI middleware, `opentelemetry` (extra). |
| `src/obslog/testing/` | Public test helpers (see below). |
| `src/obslog/plugins.py` | Entry-point `discover()` + `Registry`. |
| `tests/unit/`, `tests/benchmarks/` | Unit tests; benchmarks (deselected by default). |

## Architecture in one screen (see ADR-0001)

Typed **facade + sink back-end** with a stable, versioned **Record**:

`Logger.info("event", **fields)` → gate on `is_enabled(level)` → build immutable typed
`Record` → `Telemetry` provider dispatches to each `Sink` → inside a `Pipeline` sink:
ordered `Processor`s (enrich → **redact** → sample) → `Formatter`/`Exporter` (optionally
wrapped in `Batching`). Ambient correlation (`execution_id`, `trace_id`, …) flows via
`contextvars`.

**Layering rule:** `obslog.api` (the facade + protocols) never imports concrete sinks or
formatters; `Logger` depends only on the `Provider` protocol. `core.provider` imports
`api.logger` (one direction). Keep this DAG intact.

## Public API (stable; only these are public — `API-017`)

- Top level: `get_logger`, `configure`, `configure_from_file`, `configure_from_env`,
  `configure_from_mapping`, `context`, `new_id`, `lazy`, `Logger`, `Level`, `Telemetry`,
  `Lazy`.
- `obslog.sinks`: `Stream`, `Memory`, `Null`, `Multi`, `Pipeline`, `Batching`.
- `obslog.formats`: `json`, `console`, `JsonFormatter`, `ConsoleFormatter`.
- `obslog.processors`: `Redact`, `Sample`, `Enrich`.
- `obslog.diagnostics`: `CodeRegistry`, `ErrorCode`, `UnknownErrorCode`, `CheckCodes`,
  `hint`, `build_bundle`, `bundle_to_json`, `BundleSink`.
- `obslog.testing`: `MemorySink`, `NullSink`, `capture`, `null_logger`, `FrozenClock`,
  `SequentialIds`, `snapshot`, `snapshot_json`, `normalize_record`.
- `obslog.integrations`: `LoggingSink`, `ObslogHandler`, `ASGICorrelationMiddleware`;
  `obslog.integrations.opentelemetry`: `OTelExporter`, `record_to_otel` (needs `[otel]`).
- `obslog.plugins`: `discover`, `Registry`.

Anything with a leading underscore, or not in the lists above, is private.

## Key conventions (match these when writing code or examples)

- **Events are stable dotted names + fields**, not format strings: `log.info(
  "order.completed", order_id=7)` — not `log.info("order %s done", oid)`.
- `bind()` is **immutable** — returns a new `Logger`; never mutate the receiver.
- Reserved kwargs are promoted onto the Record (`component`, `request_id`, `trace_id`,
  `span_id`, `execution_id`, `parent_execution`, `operation`, `phase`, `error`,
  `error_code`, `tags`, `hint`, `message`, `duration_ns`); everything else becomes
  `metadata`.
- Levels map to OpenTelemetry severity numbers: `TRACE=1, DEBUG=5, INFO=9, WARNING=13,
  ERROR=17, CRITICAL=21`.
- JSON output is deterministic (sorted keys). Redaction must run before any exporter.
- `error_code` is a stable, namespaced string (an AI join key); the SDK defines none.

## Setup & commands

```bash
python -m pip install -e ".[dev]"     # editable install with tooling
# extras: ".[yaml]"  ".[otel]"  ".[docs]"
```

Without installing, run against the source tree with `PYTHONPATH=src`.

```bash
ruff check .                 # lint (whole repo)
ruff format --check .        # format check — see gotcha below
mypy                         # strict types (src only)
pytest                       # unit tests (benchmarks are deselected)
pytest --cov                 # with coverage (gate: 90%)
pytest tests/benchmarks -m benchmark   # run benchmarks explicitly
mkdocs serve                 # preview docs
mkdocs build --strict        # docs must build clean
```

## Quality gates (all must pass; CI enforces on 3 OS × Py3.9–3.13)

- **ruff** lint + format — pinned to `>=0.16,<0.17`.
- **mypy** `--strict` on `src` (target `python_version = 3.10`; runtime supports 3.9 via
  `from __future__ import annotations`).
- **pytest** green; **coverage ≥ 90%**.
- **mkdocs build --strict** succeeds.
- Public symbols are fully typed and documented; `py.typed` ships.

## Extending obslog

Extension points are `typing.Protocol`s (no base classes): `Sink`, `Processor`,
`Formatter`, `Exporter`, `ContextExtractor`, `Clock`, `IdGenerator` (in
`obslog.api.protocols`). To add one, implement the method(s) by structural typing:

```python
class CountingSink:
    def __init__(self) -> None:
        self.count = 0

    def emit(self, record) -> None:  # satisfies the Sink protocol
        self.count += 1
```

- New integrations that need third-party libs go in `obslog/integrations/` behind an
  **extra** (lazy import; core stays zero-dependency). Never add a hard dependency to the
  core.
- Plugins in other packages advertise via entry points (`obslog.sinks`,
  `obslog.processors`, `obslog.exporters`) discovered by `obslog.plugins.discover`.

## Testing helpers

Use `obslog.testing`: `capture()` (context manager collecting records from the default
provider), `MemorySink`, `NullSink`, `null_logger()`, deterministic `FrozenClock` /
`SequentialIds` (inject into a `Telemetry`), and `snapshot()` / `snapshot_json()` /
`normalize_record()` for golden tests (they normalize volatile fields while preserving
correlation structure). `tests/conftest.py` resets the default provider around each test.

## Project-specific gotchas

- **ruff 0.16 formats Python code blocks inside Markdown.** Any ` ```python ` fence in
  `.md` files (including this one, `README.md`, `docs/`) is format-checked in CI. Run
  `ruff format .` after editing docs.
- Version is **static** (`0.1.0`) in `pyproject.toml` and `src/obslog/__init__.py`; keep
  them in sync. Migration to `hatch-vcs` (tag-derived) is a future task.
- The OpenTelemetry end-to-end test is guarded by `importorskip`; it runs only when
  `opentelemetry-sdk` is installed and skips otherwise.
- Benchmarks live in `tests/benchmarks/`, are marked `benchmark`, and are deselected by
  default via `addopts = -m 'not benchmark'`.
- Not yet on PyPI: `release.yml` (Trusted Publishing + SBOM + Sigstore) fires on a GitHub
  *Release*, which is intentionally not cut until PyPI Trusted Publishing is configured.

## When making a change — checklist

1. Identify (or add) the `PRODUCT.md` requirement ID it serves.
2. Keep it domain-agnostic and LLM-free (`PRIN-002`, `PRIN-008`).
3. If it touches a frozen API or the Record schema, write an ADR and follow the
   versioning/additive-evolution rules.
4. Add/extend tests (prefer property tests for processors/formatters); keep coverage up.
5. Run the full gate (ruff, mypy, pytest, mkdocs --strict).
6. Add a `CHANGELOG.md` entry under **Unreleased**.
