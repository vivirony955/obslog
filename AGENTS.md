# AGENTS.md — working on obslog

Knowledge base for LLMs / AI coding agents (and humans) working in this repository.
Read this first, then `PRODUCT.md` for the authoritative spec. This file is descriptive;
`PRODUCT.md` is normative — if they disagree, `PRODUCT.md` wins.

## What obslog is

`obslog` is a **domain-agnostic observability SDK for Python** whose output is evidence:
**stable, machine-readable, correlated** records an external AI agent (or human) can use
to reconstruct execution and localize root causes. It is a structured logger with a
**flight recorder** inside: detail is retained in bounded memory and shipped only for
the executions that fail, each with one self-contained **incident** document. The same
analysis runs after the fact on stored logs (`python -m obslog`).

Status: milestones M0–M10 delivered (spec `1.0.0-draft.6`); version `0.1.0`, pre-1.0, not
yet on PyPI. Zero required runtime dependencies.

## Non-negotiable rules (the constitution)

1. **Domain-agnostic (`PRIN-002`).** The core must never know about workflows,
   governance, LLMs, prompts, agents, HTTP, databases, or business semantics.
   Applications *provide* metadata; the SDK *carries and structures* it; it must never
   *interpret* it. New application data goes under `metadata`/`tags`, never into the
   reserved Record schema. (Integrations under `obslog/integrations/` may know their
   protocol — ASGI, OpenTelemetry — the core may not.)
2. **Never call an LLM (`PRIN-008`).** The SDK produces evidence an LLM consumes; it must
   not invoke a model or do network I/O unless an app explicitly configures an exporter
   that does. `evals/` is outside the package and may run a *user-supplied* command.
3. **Source of truth is `PRODUCT.md`.** Every change should trace to a requirement ID
   (e.g. `FR-001`, `NFR-PERF-002`, `SCHEMA-001`). If nothing covers your need, amend
   `PRODUCT.md` first, then implement.
4. **Contracts are frozen.** The public API and the reserved Record schema are expensive
   to change. Changes to a frozen `API-*`/`SCHEMA-*` contract require an ADR in
   `docs/adr/` and must follow SemVer; the Record schema evolves **additively only**
   within schema major version 1 (it is at 1.1).
5. **No hidden global mutable state (`PRIN-007`).** One explicit default provider;
   isolated `Telemetry` providers are always available.

## Repository map

| Path | What lives there |
|---|---|
| `PRODUCT.md` | Normative spec / RFC with requirement IDs. Start here. |
| `docs/adr/` | Architecture Decision Records: `0001` core architecture, `0002` `root_execution`, `0003` flight recorder, `0004` stored evidence and the CLI, `0005` record construction, `0006` production hardening, `0007` evidence beyond the process. |
| `schemas/` | Published JSON Schemas: `obslog.record.schema.json`, `obslog.bundle.schema.json`, `obslog.incident.schema.json`. |
| `src/obslog/api/` | Stable facade: `Logger`, `Level`, extension `protocols`. Must NOT import concrete sinks/formatters. |
| `src/obslog/core/` | Implementation: `record`, `context` (contextvars, `propagate`), `provider` (Telemetry + default, lifecycle, failure policy), `clock`, `ids`, `lazy`, `jsonsafe` (the one JSON encoder), `notices` (rate-limited stderr), `forksafe` (the one fork hook), `hooks` (`install_hooks`). |
| `src/obslog/sinks/` | `Stream`, `File`, `Memory`, `Null`, `Multi`, `Pipeline`, `Batching`. |
| `src/obslog/formatters/` | `JsonFormatter`, `ConsoleFormatter`; public as `obslog.formats` (`json()`, `console()`). |
| `src/obslog/processors/` | `Redact` (+ `SECRET_PATTERNS`), `Sample`, `Enrich` (run inside a `Pipeline` sink). |
| `src/obslog/config/` | `Config` schema, env (`OBSLOG_*`), file loaders (yaml/json). |
| `src/obslog/diagnostics/` | `CodeRegistry`, `CheckCodes`, `hint`, `build_bundle`/`BundleSink`, `FlightRecorder` (`recorder`), `Incident` (`incident`), `read_records`/`find_incidents`/`summarize` (`reader`), last-good sketches (`baseline`), `CrashRing`/`read_ring` (`ring`), `verify_incident` (`integrity`), `watch_incidents` (`watch`). |
| `src/obslog/integrations/` | stdlib `logging` bridge, ASGI middleware, `opentelemetry` (extra). |
| `src/obslog/cli.py`, `__main__.py` | The command line: `python -m obslog` / `obslog`. Imported by nothing else. |
| `src/obslog/testing/` | Public test helpers (see below). |
| `src/obslog/plugins.py` | Entry-point `discover()` + `Registry`. |
| `evals/` | The evidence benchmark (`evidence.py`). Not part of the package. |
| `examples/` | Runnable examples. |
| `tests/unit/`, `tests/benchmarks/` | Unit, property and conformance tests; benchmarks (deselected by default). |

## Architecture in one screen (see ADR-0001)

Typed **facade + sink back-end** with a stable, versioned **Record**:

`Logger.info("event", **fields)` → gate on `is_enabled(level)` → build immutable typed
`Record` → `Telemetry` provider dispatches to each `Sink` → inside a `Pipeline` sink:
ordered `Processor`s (enrich → **redact** → sample) → `Formatter`/`Exporter` (optionally
wrapped in `Batching`). Ambient correlation (`execution_id`, `trace_id`, …) flows via
`contextvars`.

**Flight recorder (ADR-0003).** `FlightRecorder` is a sink that wraps the live sink. It
retains every record in bounded memory per execution tree, forwards only records at or
above its `live_level`, and on a trigger (`ERROR` by default) releases that tree's
retained records downstream and hands an `Incident` to `on_incident` handlers — once at
the trigger (`final=False`) and once when the tree has settled (`final=True`). The
provider level is the *capture* level. Trees are keyed by `root_execution` (ADR-0002).

**Stored evidence (ADR-0004).** `Record.from_dict` / `read_records` turn JSON lines back
into Records; `find_incidents` replays them through `FlightRecorder` itself (there is
one implementation of the rules); `obslog.cli` puts that on a command line.

**Layering rule:** `obslog.api` (the facade + protocols) never imports concrete sinks or
formatters; `Logger` depends only on the `Provider` protocol. `core.provider` imports
`api.logger` (one direction). `config` may import `diagnostics`; `core` and `api` may
not. Keep this DAG intact.

## Public API (stable; only these are public — `API-017`)

- Top level: `get_logger`, `configure`, `configure_from_file`, `configure_from_env`,
  `configure_from_mapping`, `context`, `propagate`, `new_id`, `lazy`, `flush`,
  `shutdown`, `install_hooks`, `Logger`, `Level`, `Telemetry`, `Lazy`.
- `obslog.sinks`: `Stream`, `File`, `Memory`, `Null`, `Multi`, `Pipeline`, `Batching`.
- `obslog.formats`: `json`, `console`, `JsonFormatter`, `ConsoleFormatter`.
- `obslog.processors`: `Redact`, `Sample`, `Enrich`, `SECRET_PATTERNS`.
- `obslog.diagnostics`: `CodeRegistry`, `ErrorCode`, `UnknownErrorCode`, `CheckCodes`,
  `hint`, `build_bundle`, `bundle_to_json`, `BundleSink`, `FlightRecorder`, `Incident`,
  `IncidentDirectory`, `read_records`, `find_incidents`, `summarize`, `CrashRing`,
  `read_ring`, `verify_incident`, `watch_incidents`.
- `obslog.testing`: `MemorySink`, `NullSink`, `capture`, `null_logger`, `FrozenClock`,
  `SequentialIds`, `snapshot`, `snapshot_json`, `normalize_record`, `drill`,
  `DrillReport`, `DrillResult`, `DrillFault`.
- `obslog.integrations`: `LoggingSink`, `ObslogHandler`, `ASGICorrelationMiddleware`,
  `downstream_incident`;
  `obslog.integrations.opentelemetry`: `OTelExporter`, `OTelTraceContext`,
  `record_to_otel` (needs `[otel]`).
- `obslog.plugins`: `discover`, `Registry`.
- Command line: `python -m obslog` / `obslog` — `summary`, `incidents`, `incident`,
  `validate`, `recover`, `verify`.

Anything with a leading underscore, or not in the lists above, is private — including
`Record._of` and `Record._evolve`. Keep `docs/reference/stability.md` in step with this
list.

## Key conventions (match these when writing code or examples)

- **Events are stable dotted names + fields**, not format strings: `log.info(
  "order.completed", order_id=7)` — not `log.info("order %s done", oid)`.
- `bind()` is **immutable** — returns a new `Logger`; never mutate the receiver.
- Reserved kwargs are promoted onto the Record (`component`, `request_id`, `trace_id`,
  `span_id`, `execution_id`, `parent_execution`, `root_execution`, `operation`, `phase`,
  `error`, `error_code`, `tags`, `hint`, `message`, `duration_ns`); everything else
  becomes `metadata`.
- An **execution tree** is keyed by `root_execution` if present, else `execution_id`
  (a root omits `root_execution`). Group by that key; do not rebuild trees by walking
  `parent_execution`, which is not connected while a scope has yet to emit.
- An operation's **completion record** is the one whose `event` equals its `operation`
  and which carries `duration_ns`.
- **A log call never raises because of its arguments** (`API-019`): a failing `lazy()`
  becomes a marker; an `error` that is a mapping keeps the schema's keys and its other
  keys move to `metadata` as `error.<key>`; any other value becomes the message.
- Levels map to OpenTelemetry severity numbers: `TRACE=1, DEBUG=5, INFO=9, WARNING=13,
  ERROR=17, CRITICAL=21`.
- JSON output is deterministic (sorted keys) and always strictly valid. Serialize
  through `obslog.core.jsonsafe.dumps`, never a bare `json.dumps`: it handles `NaN`,
  sets, mixed-type keys, cycles and unencodable values without losing the record.
- Redaction must run before any exporter — and before the flight recorder. `Redact`
  masks by key, inside text (`key=value`, `"key": "value"`), and by pattern.
- **Build records with `Record._of(fields)` and copy them with `record._evolve(...)`**
  inside the SDK (ADR-0005). Do not call `Record(...)` or `dataclasses.replace` on a hot
  path, and do not read `record.__dict__`: it holds only the fields that are set.
- A processor that changes nothing returns the record it was given.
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
python evals/evidence.py     # the evidence benchmark (also asserted by a unit test)
python -m obslog --help      # the command line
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

- A sink may also offer `flush()`, `close()`/`shutdown()` and `emit_batch(records)`;
  these are discovered by capability (`getattr`), never required. A wrapper sink must
  pass them on to what it wraps.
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

A test that configures a `File` sink must close it (`obslog.shutdown()` or
`sink.close()`), or the open handle outlives the test.

## Project-specific gotchas

- **ruff 0.16 formats Python code blocks inside Markdown.** Any ` ```python ` fence in
  `.md` files (including this one, `README.md`, `docs/`) is format-checked in CI. Run
  `ruff format .` after editing docs.
- The **distribution** is named `obslog-sdk` (`obslog` on PyPI belongs to another
  project); the import name and the command are still `obslog`. Install commands and
  extras use `obslog-sdk[...]`.
- Version is **static** (`0.1.0`) in `pyproject.toml` and `src/obslog/__init__.py`; keep
  them in sync. Migration to `hatch-vcs` (tag-derived) is a future task.
- The OpenTelemetry tests are guarded by `importorskip`; they run only when
  `opentelemetry-sdk` is installed and skip otherwise. OTel's `LogRecord` constructor
  changes between releases (the logs signal is not stable), so the exporter inspects
  its signature rather than assuming one.
- Benchmarks live in `tests/benchmarks/`, are marked `benchmark`, and are deselected by
  default via `addopts = -m 'not benchmark'`. Timings drift with machine load: to
  compare two versions, run them alternately and keep the best of each.
- Property tests (`tests/unit/test_properties.py`, Hypothesis) and published-schema
  conformance tests (`tests/unit/test_schema_conformance.py`, `jsonschema`) use
  `importorskip`: both libraries are in the `dev` extra, and the tests skip without
  them. A green run that reports those files as skipped has not checked `FR-023` or the
  schema contracts.
- The Record dataclass and `schemas/obslog.record.schema.json` are checked against each
  other. Adding a reserved field means changing both, plus `_CANONICAL_ORDER` and
  `_FIELD_TYPES` in `core/record.py`, the snapshot id normalizer, and the OTel attribute
  list.
- **Speed and memory pull against each other in `Record`** (ADR-0005). Installing the
  instance dictionary makes an emit about four times faster, but a record that is
  *retained* takes about 0.8 KB instead of 0.35 KB. That is deliberate; do not "tidy"
  `Record._of` into per-field assignment without re-measuring both.
- Capturing at `DEBUG` with the flight recorder still costs CPU even when nothing is
  shipped: retained records are built.
- **Anything that owns a lock, a thread, a buffer or a file must be fork-safe**
  (`NFR-MAINT-007`): call `obslog.core.forksafe.track(self)` and implement
  `_after_fork()`. A thread must hold its owner weakly (see `Batching`, the
  recorder's courier) or the owner is never collected.
- Report SDK failures through `obslog.core.notices.Notices`, never a bare `print`:
  it is rate limited per key and never raises.
- The recorder's "now" is the record's `timestamp_monotonic_ns`, taken before its
  lock: two threads can arrive out of order by microseconds. Comparisons against
  stored deadlines must tolerate that (a zero interval must never suppress).
- **The incident document is schema 1.1** (`baseline`, `integrity`). `to_dict()` seals
  the document last: anything added to it must go in before `seal()`, or every
  document fails `verify`.
- **Baselines compare, they never interpret** (`PRIN-002`): equality of event names,
  field names and scalar values, with `type()` part of equality (`True != 1`). Do not
  add thresholds or meanings.
- The crash ring's entry marker starts with `0x1e`, which JSON always escapes; do not
  write payloads to the ring through anything but `jsonsafe.dumps`.
- `tests/unit/test_failure_modes.py` backs the production guide's "What survives
  what" table. Its process tests run a child interpreter; the fork test only runs
  where `os.fork` exists (CI's Linux and macOS jobs, not Windows).
- Environment variables are read only by `configure_from_env()` /
  `configure_from_file()`. The zero-config default does not read `OBSLOG_*`.
- `tests/unit/test_evidence_benchmark.py` asserts the evidence benchmark's result. If
  it fails, a change has made incidents lose the cause or grow: fix the change, do not
  loosen the test.
- Not yet on PyPI: `release.yml` (Trusted Publishing + SBOM + Sigstore) fires on a GitHub
  *Release*, which is intentionally not cut until PyPI Trusted Publishing is configured.
  User-facing docs therefore give the install command for the repository.

## When making a change — checklist

1. Identify (or add) the `PRODUCT.md` requirement ID it serves.
2. Keep it domain-agnostic and LLM-free (`PRIN-002`, `PRIN-008`).
3. If it touches a frozen API or the Record schema, write an ADR and follow the
   versioning/additive-evolution rules.
4. Add/extend tests (prefer property tests for processors/formatters); keep coverage up.
5. Run the full gate (ruff, mypy, pytest, mkdocs --strict).
6. Add a `CHANGELOG.md` entry under **Unreleased**, and update
   `docs/reference/stability.md` if the public surface changed.
