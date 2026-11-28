# obslog — Product Specification (RFC)

> **This document is the source of truth for the `obslog` project.**
> Every architectural decision, line of implementation, document, test, and future
> feature MUST trace back to a requirement in this specification. If code and this
> document disagree, this document wins until it is formally amended. If a need
> arises that this document does not cover, amend this document *first*, then build.

---

## 0. Document control

| Field | Value |
|---|---|
| **Title** | obslog — AI-Native Observability SDK, Product Specification |
| **Spec version** | 1.0.0-draft.6 |
| **Status** | Draft — under review |
| **Type** | RFC / normative product specification |
| **Target SDK release** | obslog 1.0.0 |
| **Last updated** | 2026-11-28 |
| **Supersedes** | — |
| **Related** | `docs/adr/ADR-0001-architecture.md` (architecture decision); `docs/adr/ADR-0002-root-execution.md`; `docs/adr/ADR-0003-flight-recorder.md`; `docs/adr/ADR-0004-stored-evidence.md`; `docs/adr/ADR-0005-record-construction.md`; `docs/adr/ADR-0006-production-hardening.md`; `docs/adr/ADR-0007-evidence-beyond-the-process.md`; `schemas/obslog.record.schema.json` (the wire contract); `schemas/obslog.incident.schema.json` |

### 0.1 Requirement language

The key words **MUST**, **MUST NOT**, **REQUIRED**, **SHALL**, **SHALL NOT**,
**SHOULD**, **SHOULD NOT**, **RECOMMENDED**, **MAY**, and **OPTIONAL** are to be
interpreted as described in RFC 2119 / RFC 8174.

### 0.2 Requirement identifiers and traceability

Every normative statement carries a stable identifier so downstream work can cite
it (`FR-007`, `NFR-PERF-002`, …). Identifiers are **append-only and immutable**:
once assigned, an ID is never reused or renumbered. A retired requirement is marked
`DEPRECATED` but keeps its ID. Pull requests, ADRs, and tests SHOULD reference the
requirement IDs they satisfy or change.

ID prefixes:

| Prefix | Domain |
|---|---|
| `PRIN` | Guiding principle (non-negotiable) |
| `FR` | Functional requirement |
| `API` | Public API requirement |
| `SCHEMA` | Record schema / data contract requirement |
| `CTX` | Context & correlation requirement |
| `CFG` | Configuration requirement |
| `EXT` | Extension point / plugin requirement |
| `DIAG` | AI-native diagnostics requirement |
| `NFR-PERF` | Performance non-functional requirement |
| `NFR-SEC` | Security & privacy non-functional requirement |
| `NFR-COMPAT` | Compatibility / interop non-functional requirement |
| `NFR-MAINT` | Maintainability / quality non-functional requirement |
| `REL` | Packaging & release-engineering requirement |
| `DOC` | Documentation requirement |

### 0.3 Amendment process

1. Open a change proposal that names the affected requirement IDs.
2. If the change alters a frozen public contract (any `API-*` or `SCHEMA-*` marked
   *frozen*), it MUST be accompanied by an ADR and follow the versioning policy in §16.
3. On acceptance, bump the spec version (semver of the spec itself), update §0,
   and record the change in §22 (Spec changelog).

---

## 1. Abstract

`obslog` is a domain-agnostic, AI-native observability SDK for Python. Its first
shipped capability is **structured logging**, but it is architected as an
observability platform whose data model, pipeline, and extension points extend to
execution tracing, timelines, metrics, audit events, and diagnostics **without
breaking changes**.

Traditional logging answers *"what happened?"*. `obslog` is designed so that its
output answers *"what happened, why, what evidence exists, and how can an external
AI agent efficiently reconstruct and diagnose the root cause?"* — by emitting
**stable, machine-readable, correlated evidence** rather than human prose. The SDK
itself never calls an LLM; it produces the deterministic evidence an LLM (or a
human) consumes.

Evidence is only useful if it exists when it is needed and can be handed over. So the
SDK also keeps the detailed records of each unit of work in bounded memory and, when
one fails, releases that detail and produces a single self-contained **incident**
document for it (§13.1) — and it can do the same after the fact, on records that were
stored (§13.2).

---

## 2. Motivation & problem statement

Mature logging libraries optimize for *human-read* output and *string* messages.
AI-assisted debugging needs the opposite: a stable schema, machine-readable fields,
explicit correlation across calls and async boundaries, stable error identifiers,
and deterministic serialization. Existing tools force a choice between developer
ergonomics (loguru), composability (structlog), ubiquity (stdlib `logging`), and a
rigorous signal model (OpenTelemetry) — and none treat *AI-consumable evidence* as
the primary output contract.

`obslog` exists to close that gap: an SDK that is ergonomic for humans, rigorous as
infrastructure, and **first-class for machine diagnosis**, while remaining strictly
domain-agnostic so it can be a foundational dependency across unrelated systems.

---

## 3. Product vision & guiding principles

> Vision: *the reference Python SDK for emitting deterministic, AI-consumable
> evidence about program execution.*

The following principles are **binding constraints** on every decision.

- **PRIN-001 — Architecture over speed of delivery.** Decisions optimize for
  long-term maintainability, stability, and evolution, never for quick
  implementation.
- **PRIN-002 — Strictly domain-agnostic.** The SDK MUST NOT contain knowledge of
  workflows, governance, LLMs, prompts, agents, APIs, databases, or repositories.
  Applications *provide* metadata; the SDK *carries and structures* metadata; the
  SDK MUST NOT *interpret* business semantics.
- **PRIN-003 — Evidence, not narrative.** Output is structured, stable, and
  machine-readable first; human readability is a rendering concern at the edge.
- **PRIN-004 — Stable contracts are sacred.** The public API and the Record schema
  are treated as expensive to change; they evolve additively under an explicit
  versioning policy.
- **PRIN-005 — Pay for what you use.** Disabled telemetry costs approximately
  nothing; work is gated before it is performed.
- **PRIN-006 — Composition over inheritance; no required base classes.** Extension
  happens through small, duck-typed protocols.
- **PRIN-007 — No hidden global mutable state.** There is at most one *explicit*
  default provider; isolated providers are always available; nothing reaches into
  shared mutable singletons by surprise.
- **PRIN-008 — The SDK never calls an LLM** and never performs network I/O unless an
  application explicitly configures an exporter that does.
- **PRIN-009 — Testability is a feature.** The SDK must be trivial to test, and must
  make its *users'* code trivial to test.
- **PRIN-010 — Zero required runtime dependencies** for the core (stdlib only).
  Every integration is optional.

---

## 4. Goals & non-goals

### 4.1 Goals (normative)

- **G-1** Deterministic, machine-readable, correlated evidence as the primary output.
- **G-2** Best-in-class developer ergonomics for the common case.
- **G-3** A data model and pipeline that extend to tracing, metrics, audit, and
  diagnostics without breaking changes.
- **G-4** First-class testability for the SDK and its users.
- **G-5** A small, stable, well-specified extension surface that supports an
  ecosystem of plugins.
- **G-6** Production-grade performance, security, and supply-chain posture.

### 4.2 Non-goals (normative)

- **NG-1** Not a log aggregator, storage backend, query engine, or UI.
- **NG-2** Not an LLM client; the SDK never invokes a model (`PRIN-008`).
- **NG-3** No domain/business semantics in the core (`PRIN-002`).
- **NG-4** Not a metrics time-series database (metrics, when added, are emitted, not stored).
- **NG-5** No mandatory global logger and no required dependency-injection framework.
- **NG-6** Not a configuration management system; configuration is intentionally minimal.

---

## 5. Terminology (glossary)

| Term | Definition |
|---|---|
| **Record** | The immutable, typed, schema-versioned unit of evidence emitted by the SDK (a log event today; the base type for future signals). |
| **Event name** | A stable, dotted, machine-friendly identifier for *what occurred* (e.g. `order.completed`). Not a human sentence. |
| **Logger** | The thin, immutable front-end (*facade*) that constructs Records and dispatches them. |
| **Provider (`Telemetry`)** | The object owning configuration, level, resource attributes, and the active sink graph. |
| **Sink** | A back-end that receives Records (the minimal extension contract). |
| **Processor** | An ordered, typed transform applied to Records inside a sink (enrich/redact/sample). |
| **Formatter** | Serializes a Record to bytes/str (JSON, console, logfmt). |
| **Exporter** | A sink that emits Records to an external system (OTLP, CloudWatch, …). |
| **Bound context** | Fields attached to a logger immutably via `bind()`. |
| **Ambient context** | Correlation fields propagated implicitly via `contextvars`. |
| **Resource** | Attributes describing the emitting entity (service name, version, environment, host, pid). |
| **Diagnostic bundle** | A correlated, redacted, deterministically-ordered serialization of an execution subtree for AI/human diagnosis. |
| **Execution tree** | Every record of one unit of work: a root execution and the scopes nested beneath it, identified by `root_execution` (or by `execution_id` for the root itself). |
| **Flight recorder** | An optional sink that retains recent records in bounded memory and ships detail only for the execution trees that fail. |
| **Incident** | The evidence captured for one failure of one execution tree: a single, self-contained document for an external AI agent or a human. |
| **Capture level** | The provider threshold when a flight recorder is in use: what is built and retained, as opposed to the *live level*, which is what is shipped as it happens. |
| **Stored records** | Records after they have left the process: JSON lines in a file, a container log, or a log store. |

---

## 6. Personas & primary use cases

- **P1 — Application engineer.** Wants `get_logger`, structured calls, automatic
  correlation, zero config to start. (Drives `API-*`, `CFG-*`.)
- **P2 — Library author.** Needs to emit telemetry without forcing a backend or
  polluting global state; depends only on the stable API. (Drives `PRIN-007`,
  `EXT-*`, `NFR-COMPAT-*`.)
- **P3 — Platform/SRE engineer.** Configures sinks/exporters, redaction, sampling,
  batching across a fleet via env/files. (Drives `CFG-*`, `EXT-*`, `NFR-PERF-*`.)
- **P4 — AI diagnostic agent (machine consumer).** Consumes Records and diagnostic
  bundles against a published schema to reconstruct execution and localize root
  cause. (Drives `DIAG-*`, `SCHEMA-*`.)
- **P5 — Plugin author.** Implements a `Sink`/`Exporter`/`ContextExtractor` against
  the protocols, distributed as a separate package. (Drives `EXT-*`.)

---

## 7. Architecture overview (normative summary)

The selected architecture (full rationale and rejected alternatives in
`docs/adr/ADR-0001-architecture.md`) is a **typed facade + sink back-end with a
stable, versioned Record schema**:

```
 user code
    │  obslog.get_logger(__name__).info("order.completed", order_id=…)
    ▼
┌─────────────┐   builds immutable, typed     ┌──────────────┐
│   Logger    │ ────────────────────────────► │    Record    │
│  (facade)   │   (after is_enabled gate)     │ (schema v1)  │
└─────────────┘                               └──────┬───────┘
       │ resolves active                              │ dispatched by
       ▼                                              ▼
┌─────────────┐        ┌───────────────── Sink ──────────────────┐
│  Telemetry  │ ─────► │ [Processors: enrich → redact → sample] → │
│ (provider)  │        │  Formatter → write/Exporter (opt. batch) │
└─────────────┘        └──────────────────────────────────────────┘
       ▲
       │ ambient correlation (contextvars): execution_id / trace_id / …
```

- **FR-001** The front-end (`Logger`) MUST be immutable and MUST construct a typed
  `Record`; it MUST check `is_enabled(level)` *before* constructing the Record or
  evaluating lazy fields (`PRIN-005`).
- **FR-002** The back-end contract (`Sink`) MUST be minimal and stable so that
  third parties can implement it without depending on SDK internals (`EXT-*`).
- **FR-003** The provider (`Telemetry`) MUST own configuration and the sink graph;
  there MUST be at most one *explicit* default provider, and isolated providers
  MUST be constructible (`PRIN-007`).
- **FR-004** Processors MUST be an ordered, typed stage *inside* a sink, never the
  core architecture, and MUST run redaction before any exporter (`NFR-SEC-002`).
- **FR-005** Batching/async delivery MUST be an optional sink concern, never part of
  the core `Sink` contract or the synchronous default path.
- **FR-006** The same pipeline (Record → Sink → Processor → Formatter/Exporter) MUST
  be the path for all future signal types; new signals are new `Record` subtypes,
  not new pipelines.
- **FR-007** Sampling MUST decide per execution tree (`CTX-006`), not per record, so
  that an execution that is kept is kept whole; the verdict MUST be a pure function
  of the tree's key, so every process reaches the same one. Records that belong to
  no execution are sampled individually.
- **FR-008** The SDK MUST provide a file sink that writes one formatted line per
  record and bounds what it keeps by size-based rotation, so a host without a log
  collector has a complete, bounded delivery path with no further dependency.

---

## 8. The Record — data contract (normative)

The Record is the central contract and the most expensive thing to change. It is
defined normatively here and formally in `schemas/obslog.record.schema.json`.

### 8.1 Field reference

Fields are split into **reserved/well-known** (stable schema; the "semantic
conventions") and the **open `metadata` namespace** owned by the application.

| Field | Type | Origin | Req. | Notes |
|---|---|---|---|---|
| `schema_version` | string | SDK | MUST | e.g. `"1.1"`; governs evolution (§8.3). |
| `timestamp` | string (RFC3339/ISO-8601, UTC) | auto | MUST | Wall-clock. |
| `timestamp_monotonic_ns` | int | auto | SHOULD | Monotonic source for ordering/duration. |
| `event` | string | caller | MUST | Stable dotted name; not a sentence. |
| `message` | string | caller | MAY | Optional human text; never the join key. |
| `level` | string enum | caller | MUST | See §9. |
| `severity_number` | int (1–24) | SDK | MUST | OTel-aligned (§9). |
| `severity_text` | string | SDK | MUST | Canonical name of the level. |
| `component` | string | caller | SHOULD | Logical subsystem. |
| `module` | string | auto | SHOULD | Python module. |
| `function` | string | auto | SHOULD | Enclosing function/qualname. |
| `caller` | object `{file,line,function?}` | auto (**opt-in**) | MAY | Stack inspection; off by default for perf (`NFR-PERF-004`). |
| `execution_id` | string | context | SHOULD | Unit-of-work id; root of the causal tree. |
| `request_id` | string | context | MAY | Inbound request correlation. |
| `trace_id` | string | context | MAY | Distributed trace id (OTel-compatible form). |
| `span_id` | string | context | MAY | Current span/operation id. |
| `parent_execution` | string | context | MAY | Parent unit-of-work; builds causal chains. |
| `root_execution` | string | context | MAY | Root of the causal tree (`CTX-006`); absent when the record's own execution is the root. *Added in schema 1.1.* |
| `operation` | string | caller | MAY | From `log.operation(...)` or explicit. |
| `phase` | string | caller | MAY | Sub-stage of an operation. |
| `duration_ns` | int | auto | MAY | Set by operation scope. |
| `error` | object `{type,message,stack?,code?}` | caller | MAY | Structured exception. |
| `error_code` | string | caller | MAY | **Stable** identifier (§13); primary AI join key. |
| `tags` | array<string> | caller | MAY | Flat labels for filtering. |
| `metadata` | object | caller | MAY | Arbitrary app-defined data; the open namespace. |
| `hint` | object | caller | MAY | App-supplied diagnostic hint; SDK carries it verbatim. |
| `resource` | object | SDK/config | SHOULD | `service.name`, `service.version`, `deployment.environment`, `host.name`, `process.pid`. |

### 8.2 Schema rules

- **SCHEMA-001 (frozen contract)** The reserved field set, their names, and their
  types constitute a frozen contract in 1.0. Changes follow §16.
- **SCHEMA-002** Application-defined data MUST live under `metadata` or `tags`.
  Business semantics MUST NOT enter the reserved field set (`PRIN-002`).
- **SCHEMA-003** Reserved field names are namespaced and MUST NOT collide with the
  `metadata` namespace; the SDK MUST NOT silently overwrite reserved fields with
  user input.
- **SCHEMA-004** Records MUST be immutable once constructed.
- **SCHEMA-005** Serialization MUST be deterministic: stable key ordering and stable
  encoding for identical inputs (`DIAG-004`).
- **SCHEMA-006** Unknown reserved fields encountered by a consumer of a *newer*
  schema MUST be ignorable; producers MUST only add fields additively within a
  major schema version.
- **SCHEMA-009** Schema version 1.1 adds the optional reserved field
  `root_execution` (additive under `SCHEMA-008`; ADR-0002). A consumer written
  against 1.0 ignores it (`SCHEMA-006`).

### 8.3 Schema versioning

- **SCHEMA-007** `schema_version` is independent of the SDK package version.
- **SCHEMA-008** Within a major schema version, only additive changes (new optional
  fields) are permitted. Removing/renaming/retyping a reserved field, or changing
  required-ness in a breaking way, requires a major schema version bump and an ADR.

---

## 9. Severity / level model (normative)

- **API-010** The SDK exposes named levels: `TRACE`, `DEBUG`, `INFO`, `WARNING`,
  `ERROR`, `CRITICAL`.
- **API-011** Each level maps to an OpenTelemetry-aligned `severity_number` so that
  future OTel export is lossless and ordering is stable:

  | Level | `severity_number` | OTel band |
  |---|---|---|
  | `TRACE` | 1 | TRACE (1–4) |
  | `DEBUG` | 5 | DEBUG (5–8) |
  | `INFO` | 9 | INFO (9–12) |
  | `WARNING` | 13 | WARN (13–16) |
  | `ERROR` | 17 | ERROR (17–20) |
  | `CRITICAL` | 21 | FATAL (21–24) |

- **API-012** Level comparison MUST use `severity_number`. The intra-band values are
  reserved for future fine-grained levels without breaking ordering.

---

## 10. Public API specification (normative)

The full learnable surface is intentionally small. Signatures below are **frozen
contracts** for 1.0 unless marked *provisional*.

```python
import obslog

# Acquisition
log = obslog.get_logger(__name__)                 # API-001 cheap handle to active provider

# Emission (event NAME + fields; NOT a format string)            # API-002
log.trace(event, /, **fields)
log.debug(event, /, **fields)
log.info(event, /, **fields)
log.warning(event, /, **fields)
log.error(event, /, *, error=None, error_code=None, **fields)
log.critical(event, /, *, error=None, error_code=None, **fields)
log.log(level, event, /, **fields)                # API-003 generic form

# Immutable bound context                                         # API-004
log = log.bind(**fields)            # returns a new Logger
log = log.try_unbind(*keys)         # returns a new Logger; no error if absent

# Ambient correlation (contextvars), sync + async                 # API-005
with obslog.context(execution_id=..., trace_id=..., **fields):
    ...

# Operation/span scope: auto duration, parent linkage, error capture  # API-006 (provisional surface, stable concept)
with log.operation(name, *, phase=None, **fields) as op:
    op.set(**fields)                # attach evidence to the operation

# Lazy fields: evaluated only if the level is enabled             # API-007
log.debug(event, snapshot=obslog.lazy(lambda: expensive()))

# Id helpers                                                      # API-008
obslog.new_id()                     # opaque, sortable correlation id

# Configuration (all optional — see §12)                          # API-009
obslog.configure(level="INFO", sinks=[...], resource={...})
obslog.configure_from_file(path)
obslog.configure_from_env()

# Isolated provider — no global state                             # API-013
t = obslog.Telemetry(level="DEBUG", sinks=[obslog.sinks.Memory()])
lib_log = t.get_logger("mylib")

# Lifecycle: deliver what sinks hold; release what they own       # API-020
obslog.flush()
obslog.shutdown()

# Carry ambient context into a worker thread                     # CTX-007
executor.submit(obslog.propagate(work), *args)

# Record how a process ends; deliver what is buffered on SIGTERM # API-021
obslog.install_hooks()
```

Binding API rules:

- **API-014** `bind()` MUST return a new `Logger`; the receiver MUST be unchanged
  (`PRIN-006`, `PRIN-007`).
- **API-015** Emission methods MUST NOT raise on serialization/sink failure by
  default; failures are handled per the resilience policy (`NFR-MAINT-004`).
- **API-016** There MUST be no "incomplete call" footgun: any emission method call
  is, by itself, a complete emission.
- **API-017** Only symbols re-exported from `obslog.__init__` (and documented
  submodules `obslog.sinks`, `obslog.formats`, `obslog.processors`,
  `obslog.diagnostics`, `obslog.testing`, `obslog.integrations`, `obslog.plugins`)
  are public API; everything else is private and may change.
- **API-018** All public symbols MUST carry type annotations and docstrings; the
  package MUST ship `py.typed` (`NFR-COMPAT-004`, `DOC-006`).
- **API-019** An emission method MUST NOT raise because of what it was given. A lazy
  field whose evaluation fails is recorded as a marker naming the failure; an
  `error` that is not an exception is still recorded (a mapping keeps the keys the
  schema defines and its other keys move to `metadata` as `error.<key>`; any other
  value becomes the message), so that every emitted record conforms to the
  published schema (`SCHEMA-001`).
- **API-020** A provider MUST offer `flush()` (deliver what its sinks are holding)
  and `shutdown()` (flush, then release what they own), both safe to repeat, and the
  module MUST offer the same for the default provider without creating one
  (`NFR-MAINT-006`).
- **API-021 (process hooks)** The SDK MUST offer an opt-in way to record an exception
  that ends the program or a thread, and to deliver what the sinks hold when the
  process is told to stop (`SIGTERM` by default), whose default action would otherwise
  end the interpreter without running `atexit`. The hooks MUST then do what would have
  happened without them: the previous hook runs, and a signal whose previous action
  was the default still ends the process with that signal. A signal handler MUST NOT
  be able to deadlock the process on a lock held by the thread it interrupted.
  Nothing is installed unless the application asks (`NFR-COMPAT-005`).

---

## 11. Context & correlation model (normative)

- **CTX-001** Ambient context MUST be implemented with `contextvars` so correlation
  fields propagate across function calls, threads (per-context), and `async`/`await`
  boundaries without manual threading.
- **CTX-002** `obslog.context(...)` MUST be a context manager that sets fields on
  entry and restores the previous state on exit, exception-safe.
- **CTX-003** Field precedence at Record construction MUST be deterministic and
  documented: explicit call fields > bound context > ambient context > provider
  defaults.
- **CTX-004** `execution_id` and `parent_execution` MUST enable reconstruction of a
  causal execution tree; entering a nested operation SHOULD set the child
  `execution_id` and link `parent_execution` automatically.
- **CTX-005** Context propagation MUST NOT leak between unrelated tasks; each
  logical unit of work observes only its own and inherited context.
- **CTX-006** A record emitted inside a nested execution scope MUST carry
  `root_execution`, the `execution_id` of the root of its causal tree, so that
  every record of a unit of work can be grouped from any single record without
  following parent links. A record whose own execution is the root MUST omit it;
  the group key of a record is therefore `root_execution` if present, otherwise
  `execution_id`. `operation()` MUST maintain it automatically; an application
  linking executions by hand MAY supply it. (Parent links alone cannot do this: a
  scope that has not emitted yet is invisible, so the tree is not connected until
  that scope completes.)
- **CTX-007** A new thread starts with an empty ambient context (`CTX-005`). The SDK
  MUST provide a way to carry the submitter's context into work handed to another
  thread (`obslog.propagate`), giving each invocation its own copy so that what the
  worker binds does not leak back.

---

## 12. Configuration (normative)

- **CFG-001** The SDK MUST NOT require any configuration file or environment
  variable to function.
- **CFG-002** Configuration precedence (highest wins): runtime overrides → env vars
  → config file → built-in defaults.
- **CFG-003** The canonical configuration form is a typed Python object/dataclass
  schema; YAML and JSON loaders MUST deserialize into that same schema (single
  validation path).
- **CFG-004** Supported inputs MUST include: Python objects, YAML, JSON, environment
  variables, and runtime overrides.
- **CFG-005** Environment variables use the `OBSLOG_` prefix (e.g. `OBSLOG_LEVEL`,
  `OBSLOG_FORMAT`, `OBSLOG_SINK`, `OBSLOG_REDACT`).
- **CFG-006 (zero-config default)** With no configuration, the first `get_logger`
  MUST lazily install a sane default: `INFO` level; console formatter when stderr is
  a TTY, JSON otherwise; output to stderr.
- **CFG-007** Invalid configuration MUST fail fast with precise, actionable errors
  (e.g. an unknown level lists the valid level names).
- **CFG-008** YAML support MUST be an optional extra (`obslog-sdk[yaml]`); core MUST NOT
  depend on a YAML library (`PRIN-010`).
- **CFG-009** Configuration files and environment variables MUST be able to enable
  the flight recorder (§13.1) without code: `capture_level` (what is built and
  retained; at or below `level`, which remains what is shipped as emitted) and
  `incident_dir` (a directory receiving one incident document per failure), with
  `OBSLOG_CAPTURE_LEVEL` and `OBSLOG_INCIDENT_DIR`. Combining either with sampling
  (`sample_rate`) MUST be rejected (`CFG-007`), because sampling would discard the
  evidence the recorder retains.
- **CFG-010** Configuration files and environment variables MUST also be able to
  select the file sink (`sink: file`, `path`, `max_bytes`, `backups`), to mask
  recognizable credential shapes (`redact_secrets`), and to record source locations
  (`capture_caller`), each with an `OBSLOG_*` variable. A `path` without the file
  sink, or the file sink without a `path`, MUST be rejected (`CFG-007`).
- **CFG-011** Configuration files and environment variables MUST be able to choose
  where incident handlers run (`incident_delivery`: `inline` or `background`;
  `OBSLOG_INCIDENT_DELIVERY`; `DIAG-017`).
- **CFG-012** Configuration files and environment variables MUST be able to enable the
  crash ring (`crash_ring`, `crash_ring_bytes`; `OBSLOG_CRASH_RING`,
  `OBSLOG_CRASH_RING_BYTES`; `DIAG-018`) and to seal incident documents with a key
  (`incident_key`, `OBSLOG_INCIDENT_KEY`; `DIAG-020`).

---

## 13. AI-native diagnostics (normative)

- **DIAG-001 (evidence not narrative)** The SDK MUST favor structured, machine-
  readable fields over prose (`PRIN-003`).
- **DIAG-002 (correlation)** Records MUST be correlatable into an execution tree via
  `execution_id`/`parent_execution`/`trace_id`/`span_id` (`CTX-004`).
- **DIAG-003 (stable error identifiers)** `error_code` MUST be a stable, namespaced
  string suitable as a clustering/join key; the SDK MAY support an application-
  registered code registry for validation but MUST NOT define any codes itself
  (`PRIN-002`).
- **DIAG-004 (determinism)** Serialization MUST be deterministic and reproducible
  given identical inputs and identical resolved context (`SCHEMA-005`).
- **DIAG-005 (diagnostic hints)** The SDK MUST carry an application-supplied `hint`
  object verbatim and MUST NOT interpret its contents.
- **DIAG-006 (diagnostic bundle)** The SDK MUST provide an exporter that serializes a
  correlated execution subtree into a single, redacted, deterministically-ordered
  document suitable for handoff to an external AI agent.
- **DIAG-007 (published contract)** A formal JSON Schema for the Record MUST be
  published and versioned (`schemas/obslog.record.schema.json`) as the machine
  contract for consumers.
- **DIAG-008** The SDK MUST NOT call an LLM or perform diagnosis itself (`PRIN-008`).

### 13.1 Flight recorder and incidents

Detailed evidence is what localizes a root cause, and it is what production systems
cannot afford to ship continuously. The flight recorder keeps that evidence in
memory and ships it only for the executions that fail (rationale and rejected
alternatives: ADR-0003).

- **DIAG-009 (flight recorder)** The SDK MUST provide an optional sink that retains
  recent records in bounded memory, grouped by execution tree (`CTX-006`), and
  forwards to its downstream sink only records at or above a configured *live*
  level. It MUST NOT alter the `Sink` contract (`FR-005`) or the records it handles
  (`SCHEMA-004`).
- **DIAG-010 (tail-triggered release)** When a record satisfies the recorder's
  *trigger*, the recorder MUST forward downstream the retained, not-yet-forwarded
  records of that record's execution tree, in emission order, ahead of the trigger
  record, and MUST forward no record more than once. It SHOULD then forward every
  record of that tree as emitted for a bounded window.
- **DIAG-011 (incident document)** On a trigger the recorder MUST be able to hand
  application-supplied handlers a single, deterministic, self-contained document for
  the execution tree, whose schema is published and versioned independently
  (`schemas/obslog.incident.schema.json`). The document MUST contain each record
  once, a causal outline that refers to records by index and states whether each
  scope had completed, and the index of the triggering record. A scope's status is
  derived from its completion record: the record of that execution whose `event`
  equals its `operation` and which carries `duration_ns`. The document MUST be
  delivered when the incident triggers, so that the evidence does not depend on the
  process surviving; when records may still follow, it MUST be delivered again in
  final form, under the same identifier, once the execution tree has settled.
- **DIAG-012 (bounded and honest)** Retained memory MUST be bounded by
  configuration, in total and per execution tree. Incident production MUST be
  coalesced per execution tree, de-duplicated per fingerprint, and rate limited
  globally, so that a failure storm cannot amplify itself. Evidence dropped by any
  of these limits MUST be counted and reported in the incident (`truncated`,
  `suppressed`) and by the recorder; it MUST NOT be dropped silently.
- **DIAG-013 (domain-agnostic triggers)** The default trigger and the default
  fingerprint MUST depend only on reserved Record fields (severity, `event`,
  `error_code`, `error.type`). Applications MAY supply their own predicate and
  fingerprint; the SDK MUST NOT interpret application data to decide what is an
  incident (`PRIN-002`).
- **DIAG-014 (isolation)** A failing incident handler, trigger predicate, or
  fingerprint function MUST NOT affect the live path nor raise into a call site
  (`NFR-MAINT-004`), and an incident MUST still be delivered when the downstream
  sink fails. The recorder performs no I/O itself, and incident handling never
  involves a model (`PRIN-008`).
- **DIAG-016 (memory bounded in bytes)** Retained memory MUST also be boundable by an
  estimate of its size in bytes, on by default, enforced like the record bounds
  (`DIAG-012`): least recently active trees first, and the oldest records of a tree
  that exceeds the bound on its own. Estimating a record's size MUST be bounded work,
  whatever the record holds, and MUST NOT run while the recorder's lock is held.
- **DIAG-017 (background delivery)** The recorder MUST be able to run incident
  handlers on a thread of its own instead of the emitting thread, so that no
  application thread waits for a handler and a `linger` window that passes while
  nothing is emitted still settles on time. The deliveries of one incident MUST stay
  in order; the queue MUST be bounded, and what it drops counted (`DIAG-012`);
  `flush()` MUST wait for deliveries in progress for a bounded time; and the thread
  MUST NOT keep an abandoned recorder alive. Delivery on the emitting thread remains
  the default, because it makes the first delivery durable (`DIAG-011`).
- **DIAG-018 (crash ring)** The SDK MUST provide an optional sink that keeps the most
  recent records in a bounded file that survives the process being killed without
  warning, and a way to recover them and build incidents from them — including one for
  the newest records, since a killed process often logged no error. Recovery MUST skip
  entries that were partly written or overwritten rather than fail, and starting a new
  ring MUST NOT overwrite one left by a previous run.
- **DIAG-019 (last-good baseline)** The flight recorder MUST be able to learn, by
  sampling, what successful executions of a root operation have in common — the events
  they emit, and which field values are the same in every sample — and an incident
  MUST then be able to state how its execution differs: stable values that changed,
  steps it did not reach, steps the successful executions never had. It MUST compare
  names and values for equality only, never interpret them (`PRIN-002`); its memory
  and its cost per execution MUST be bounded.
- **DIAG-020 (integrity)** Every incident document MUST carry a digest of its canonical
  form, and MUST be able to carry a keyed one (HMAC) instead, so that a consumer can
  verify the document is unchanged and, with the key, where it came from. The SDK MUST
  provide the verification, in Python and on the command line.
- **DIAG-021 (incidents across units of work)** The SDK MUST let a unit of work learn
  the ids of the incidents its records raised, without knowledge of any protocol
  (`PRIN-002`). The ASGI integration MUST be able to name a request's incident in a
  response header (off by default), and the SDK MUST let a caller record a downstream
  incident it was told of, so that the two sides' incidents are joined by that id.

### 13.2 Stored evidence

Evidence outlives the process that emitted it. The analysis the SDK runs live MUST
also be available on records that have been stored (rationale: ADR-0004).

- **FR-030 (reading)** The SDK MUST be able to rebuild Records from their serialized
  form, accepting any record of schema major version 1 and ignoring reserved fields
  it does not know (`SCHEMA-006`), and to read a stream of JSON lines while
  tolerating what real log streams contain: blank lines, lines from other programs,
  a collector's prefix or wrapper. A strict mode MUST name the offending line.
- **FR-031 (offline incidents)** The SDK MUST be able to replay stored records
  through the flight recorder's analysis and return every incident in its final
  form, deterministically: the same input MUST give the same documents. Records of
  different processes MUST be replayed separately.
- **FR-032 (summary)** The SDK MUST be able to summarize stored records: counts by
  level, event and `error_code`, and the execution trees that failed.
- **FR-033 (command line)** `FR-030..032` MUST be usable from a command line
  (`python -m obslog`), reading files or standard input, with no dependency beyond
  the standard library.
- **FR-034** The command line MUST also recover crash rings into incidents (`recover`;
  `DIAG-018`) and verify incident documents (`verify`; `DIAG-020`), with an exit status
  a script can rely on.
- **DIAG-015 (evidence benchmark)** The repository MUST contain a deterministic
  benchmark that injects faults with known causes and asserts that each incident
  contains the record that reveals its cause, and how its size compares with the
  logs it replaces. The benchmark MUST NOT require a model; a hook MAY let a user
  put the same evidence to an agent of their own (`PRIN-008`).

---

## 14. Extension points & plugins (normative)

- **EXT-001** Extension points MUST be `typing.Protocol`s requiring no inheritance:
  `Sink`, `Processor`, `Formatter`, `Exporter`, `ContextExtractor`, `IdGenerator`,
  `Clock`.
- **EXT-002** The `Sink` protocol MUST be minimal and stable (conceptually:
  `emit(record)` plus `is_enabled(level)`/lifecycle as specified at implementation
  time) so third parties can implement it without SDK internals.
- **EXT-003** Plugins MUST be able to depend only on the public API layer and MUST
  NOT require changes to core to be added.
- **EXT-004** Plugin discovery MUST support Python entry points (groups such as
  `obslog.sinks`, `obslog.plugins`) and explicit registration.
- **EXT-005** Integrations (HTTP, CLI, FastAPI, Flask, Django, Celery, OpenTelemetry,
  CloudWatch, Loki, Elastic, Datadog, Splunk) MUST be implementable as `Exporter`s
  and/or `ContextExtractor`s without new core APIs.
- **EXT-006** Plugins are distributed as separate packages; the core repository MUST
  remain free of integration-specific runtime dependencies (`PRIN-010`).
- **EXT-007** Injectable `Clock` and `IdGenerator` MUST exist primarily to enable
  deterministic testing (`NFR-MAINT-003`).
- **EXT-008 (OpenTelemetry)** The OpenTelemetry exporter MUST export a record under
  its trace and span when the record's ids are W3C ids, and the integration MUST be
  able to stamp records with the ids of the active OpenTelemetry span. obslog does
  not create spans or propagate context between services.
- **EXT-009 (ASGI)** The ASGI middleware MUST accept a W3C `traceparent` header, MUST
  bound and sanitize the identifiers it takes from request headers before they
  reach a record, and MUST be able to scope each request as an operation, so the
  request is a root execution with an explicit end (`DIAG-011`).

---

## 15. Non-functional requirements

### 15.1 Performance

- **NFR-PERF-001** A disabled log call (level below threshold) MUST short-circuit
  before constructing a Record or evaluating lazy fields, at near-zero cost.
- **NFR-PERF-002** `bind()` MUST be cheap and allocate only the delta context.
- **NFR-PERF-003** The synchronous emit path MUST avoid unnecessary copies; the
  Record is constructed once and passed by reference to sinks.
- **NFR-PERF-004** Stack/caller capture MUST be opt-in because of its cost.
- **NFR-PERF-005** A committed benchmark suite MUST exist and track the enabled-emit
  and disabled-emit hot paths over time; optimization decisions MUST be
  measurement-driven (`PRIN-001`).
- **NFR-PERF-006** High-volume delivery MUST be supported via an optional batching
  sink without changing the core contract (`FR-005`).
- **NFR-PERF-007** The flight recorder's work per record MUST be independent of the
  amount of retained evidence, a trigger's work MUST be proportional to its own
  execution tree, and both MUST be covered by the committed benchmarks
  (`NFR-PERF-005`).
- **NFR-PERF-008** Building a record MUST cost in proportion to the fields that are
  set, not to the number of fields the schema defines, and a processor that changes
  nothing MUST pass the record on without copying it (rationale: ADR-0005).

### 15.2 Security & privacy

- **NFR-SEC-001** Redaction MUST be a first-class, ordered processor.
- **NFR-SEC-002** Redaction MUST run before any formatter/exporter so secrets/PII
  never reach an external system.
- **NFR-SEC-003** The SDK MUST NOT use `eval`/`exec` or execute configuration as code.
- **NFR-SEC-004** Default serialization MUST be safe (no arbitrary object code
  execution; controlled handling of non-serializable values).
- **NFR-SEC-005** Releases MUST use PyPI Trusted Publishing (OIDC, no long-lived
  tokens), signed artifacts/attestations, and a published SBOM (`REL-*`).
- **NFR-SEC-006** A documented vulnerability-reporting process MUST exist
  (`SECURITY.md`).
- **NFR-SEC-007** Redaction MUST cover where secrets actually escape, not only
  values stored under a denylisted key: the same keys where they appear inside text
  as `key=value` or `"key": "value"`, and any pattern the application supplies, in
  `message`, `error.message`, `error.stack`, `tags` and every string in `metadata`
  and `hint`. A set of patterns for credential shapes recognizable without knowing
  the application MUST be available and MUST be opt-in. The documentation MUST state
  that redaction is best effort and what it cannot recognize.

### 15.3 Compatibility & interop

- **NFR-COMPAT-001** Supported Python versions: 3.9 through the current stable
  release at 1.0; the support policy MUST be documented and CI-enforced.
- **NFR-COMPAT-002** A bridge to/from the standard library `logging` module MUST be
  provided so the SDK can adopt existing log streams and vice-versa.
- **NFR-COMPAT-003** Severity numbers and reserved field names MUST be aligned to
  OpenTelemetry to make future OTLP export non-breaking.
- **NFR-COMPAT-004** The package MUST ship `py.typed` and provide complete type
  information for the public API.
- **NFR-COMPAT-005** The SDK MUST be safe for library use: importing/using it MUST
  NOT mutate global state or emit output unless the application opts in.

### 15.4 Maintainability & quality

- **NFR-MAINT-001** Public API and Record schema changes MUST be reviewed as
  expensive, versioned contracts (§16).
- **NFR-MAINT-002** The public API MUST pass strict static type checking.
- **NFR-MAINT-003** A deterministic clock and ID generator MUST be injectable.
- **NFR-MAINT-004 (resilience)** A sink/exporter failure MUST NOT crash the
  application by default; failures are isolated and surfaced via a documented
  error-handling policy, never by raising into user call sites.
- **NFR-MAINT-005** Test coverage MUST meet a documented threshold enforced in CI.
- **NFR-MAINT-006 (failure policy and lifecycle)** One sink failing MUST NOT keep a
  record from the others, including when sinks are composed behind processors. The
  default notice of a failing sink MUST be rate limited and MUST report how many
  failures it stands for; an application MUST be able to replace it with a callback
  that receives the sink, the exception and the record. Replacing a provider's sinks
  MUST flush the ones being replaced.
- **NFR-MAINT-007 (fork safety)** After `os.fork()` every SDK object that owns a lock,
  a thread, a buffer or a file MUST start over in the child: fresh locks, its own
  background threads, none of the parent's buffered records or open incidents, and a
  default `process.pid` that names the child. The file sink MUST be able to give
  each process its own file (`{pid}` in its path), so a pre-fork server's workers do
  not rotate one file between them.
- **NFR-MAINT-008 (failure modes)** The test suite MUST exercise the failures production
  meets — a full disk, a process killed without warning, a stop signal, an uncaught
  exception, a storm of concurrent threads — and assert what evidence survives each;
  the production documentation MUST state the same.

---

## 16. Versioning & stability (normative)

- **REL-001** The SDK package follows Semantic Versioning.
- **REL-002** The Record schema is versioned independently via `schema_version`
  (§8.3).
- **REL-003** Before 1.0 (0.x) the public API MAY change with clear changelog notes;
  at 1.0 the public API and reserved schema are frozen and changeable only per
  SemVer.
- **REL-004** Deprecations MUST ship with a documented migration path and a
  deprecation period before removal.

---

## 17. Testing & quality requirements (normative)

- **FR-020** The SDK MUST provide public test helpers in `obslog.testing`:
  `MemorySink`, a `capture()` context manager, a null sink/logger, and a mock/spy
  logger.
- **FR-021** Snapshot testing MUST be supported, with normalization of volatile
  fields (timestamps, ids) for stable golden comparisons.
- **FR-022** Deterministic `Clock` and `IdGenerator` injection MUST make Records
  reproducible in tests (`NFR-MAINT-003`).
- **FR-023** The test suite MUST include unit, integration, property-based
  (formatter/processor round-trips; redaction-never-leaks), and benchmark tests.
- **FR-024 (evidence drills)** `obslog.testing` MUST provide a way to fail each
  operation scope of a unit of work in turn and report, per scope, whether an incident
  captured the failure and which fields the application declared necessary it lacks.
  It MUST NOT add cost to the logging path outside a drill.

---

## 18. Packaging, dependencies, documentation, release (normative)

- **REL-010** Build via a standards-based PEP 621 `pyproject.toml`.
- **REL-011** Core runtime dependencies MUST be empty; integrations are extras or
  separate packages (`PRIN-010`).
- **REL-012** CI MUST run lint (Ruff), format check, strict type check, tests with
  coverage, and benchmarks, across the supported Python matrix and OSes.
- **REL-013** Release automation MUST publish via Trusted Publishing with signed
  artifacts and an SBOM (`NFR-SEC-005`).
- **DOC-001** Documentation MUST follow the Diátaxis structure (tutorial / how-to /
  reference / explanation).
- **DOC-002** The doc set MUST include: README, Architecture Guide, Design Decisions
  (ADR index), Public API reference, Plugin Guide, Configuration Guide, Performance
  Guide, Migration Guide, Contribution Guide, Release Guide, and an **AI Diagnostic
  Guide**.
- **DOC-006** Every public symbol MUST be documented.

---

## 19. Implementation roadmap (traced to requirements)

| Milestone | Scope | Satisfies | Complexity | Key risk |
|---|---|---|---|---|
| **M0 — Foundation** | Repo layout, `pyproject`, CI skeleton, ADR-0001, **frozen Record JSON Schema**, this spec | REL-010..012, SCHEMA-*, DOC-002 | Low | Getting the schema right up front |
| **M1 — Logging MVP** | Levels, context, provider, facade, `bind`, Stream/Null/Memory sinks, JSON/console formatters, zero-config default | FR-001..006, API-001..018, API-010..012, CTX-001..005, CFG-006 | Medium | Hot-path & contextvars correctness |
| **M2 — Config + ops** | Object/env/file config, redaction & sampling processors, `operation()` with duration + causal linkage | CFG-001..008, FR-004, NFR-SEC-001..002, CTX-004 | Medium | Precedence clarity; async correctness |
| **M3 — Diagnostics** | Error-code registry hook, hints, diagnostic bundle exporter, snapshot testing, published schema | DIAG-001..008, FR-020..023 | Medium | Deterministic serialization guarantees |
| **M4 — Performance** | Benchmark suite, batching sink, lazy fields, gating optimization | NFR-PERF-001..006 | Med-High | Avoiding premature optimization |
| **M5 — Plugins** | Entry-point discovery, stdlib `logging` bridge, FastAPI extractor, OTel exporter | EXT-001..007, NFR-COMPAT-002..003 | Medium | Keeping core unchanged as plugins land |
| **M6 — 1.0** | Docs site, API freeze, release automation, Trusted Publishing | REL-001..013, DOC-001..006 | Med | Committing to long-term stability |
| **M7 — Incident evidence** | `root_execution`, flight recorder, incident document, recorder configuration, strict deterministic serialization | CTX-006, SCHEMA-009, DIAG-009..014, CFG-009, NFR-PERF-007 | Medium | Bounded memory and storm safety under load |
| **M8 — Usable evidence** | Stored-record reader, offline incidents and the command line; redaction inside text; cheaper record construction; lifecycle and failure policy; file sink; OpenTelemetry and ASGI trace context; thread propagation; caller capture; evidence benchmark | FR-007..008, FR-030..033, API-019..020, CTX-007, CFG-010, DIAG-015, EXT-008..009, NFR-PERF-008, NFR-SEC-007, NFR-MAINT-006 | Medium | Keeping the hot path fast while it does more |
| **M9 — Production hardening** | Memory bounded in bytes; background incident delivery; fork safety and per-process files; process hooks for uncaught exceptions and stop signals; failure-mode tests; contention benchmark | API-021, CFG-011, DIAG-016..017, NFR-MAINT-007..008 | Medium | Threads and signals in a library |
| **M10 — Evidence beyond the process** | Crash ring and `recover`; last-good baselines in incidents; integrity seals and `verify`; incident links across services; evidence drills; incident schema 1.1 | FR-024, FR-034, CFG-012, DIAG-018..021 | Medium | Staying domain-agnostic while saying what is unusual |
| *Planned* | Structured error evidence (cause chain, frames, a stack fingerprint); an agent-facing server over stored incidents; outbound trace-context propagation; a bounded, non-blocking delivery queue | — | — | Scope: each is a product decision, not a gap in the above |

---

## 20. Risks & mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Record schema lock-in | High | Freeze deliberately in M0; additive-only evolution; `schema_version`; published JSON Schema (`SCHEMA-001/008`). |
| Hot-path performance regressions | High | Level gating + lazy fields + committed benchmarks (`NFR-PERF-*`). |
| Global-state misuse | Medium | One explicit default + isolated providers (`PRIN-007`, `FR-003`). |
| Async/threading correctness | High | `contextvars`-based context with dedicated concurrency tests (`CTX-*`). |
| Scope creep into domain semantics | High | `PRIN-002` is constitutional; reviews reject domain knowledge in core. |
| Future OTel migration breakage | Medium | Pre-align severities and field names now (`NFR-COMPAT-003`). |
| Sink failures crashing apps | High | Failure isolation policy (`NFR-MAINT-004`). |
| Retained evidence exhausting memory | High | Total and per-tree bounds with least-recently-active eviction (`DIAG-012`). |
| Diagnostics amplifying a failure storm | High | Coalescing, de-duplication and a global rate limit on incidents (`DIAG-012`). |
| Pre-fork servers sharing locks, buffers and files | High | Every owner of a lock, thread, buffer or file starts over in a forked child; `{pid}` in file paths (`NFR-MAINT-007`). |
| Evidence lost when a container is stopped | High | `install_hooks()` delivers what is buffered on `SIGTERM` (`API-021`); the first incident delivery is made at the trigger (`DIAG-011`). |
| Secrets leaving the process in an incident | High | Processors run in front of the recorder, so retained evidence is already redacted (`NFR-SEC-002`). |

---

## 21. Open questions

- **OQ-1** *(Resolved, M3.)* The diagnostic bundle has its own published schema
  (`schemas/obslog.bundle.schema.json`) and its own `bundle_version`, independent of
  the Record schema.
- **OQ-2** *(Resolved, 1.0.)* `event` (stable machine name) and `message` (optional
  human text) stay strictly separate; Serilog-style message templates are not adopted,
  keeping the machine key unambiguous.
- **OQ-3** *(Resolved, 1.0; extended in M8.)* Sink failures are isolated per sink and
  surfaced with a rate-limited stderr notice; the record is not retried. An
  application may replace the notice with an `on_error` callback
  (`NFR-MAINT-006`).
- **OQ-4** *(Resolved, M1.)* `operation()`'s child-`execution_id` linkage is on by
  default; a per-call opt-out may be added later if a concrete need arises.
- **OQ-5** *(Resolved, M8.)* An execution tree rooted by
  `obslog.context(execution_id=...)` has no completion record, so an incident on it
  settles only when the `linger` window has passed (`DIAG-011`).
  `ASGICorrelationMiddleware(access_log=True)` scopes each request as an operation,
  so the incident settles when the request ends. It is opt-in because it adds one
  record per request (`EXT-009`).
- **OQ-6** *(Open.)* Should the `error` object gain structured fields — a cause
  chain, frames, a fingerprint of the stack — so that failures can be clustered when
  the application supplied no `error_code`? It would be a second additive change to
  the Record schema (1.2).

---

## 22. Spec changelog

| Spec version | Date | Change |
|---|---|---|
| 1.0.0-draft.1 | 2026-06-26 | Initial RFC derived from the architecture dossier (Phases 1–13). |
| 1.0.0-draft.2 | 2026-06-27 | Implementation delivered M0–M6 (logging, config, processors, diagnostics, performance, plugins, docs & release engineering). Resolved OQ-1..OQ-4. Public API and Record/bundle schemas ready to freeze at 1.0. |
| 1.0.0-draft.3 | 2026-11-12 | M7 incident evidence. Added `CTX-006` and `SCHEMA-009` (`root_execution`; Record schema 1.1, additive; ADR-0002); §13.1 `DIAG-009..014` (flight recorder and incident document; ADR-0003); `CFG-009`; `NFR-PERF-007`. `API-017` now names every documented public submodule. Opened OQ-5. |
| 1.0.0-draft.6 | 2026-11-28 | M10 evidence beyond the process (ADR-0007). Added `FR-024` (evidence drills), `FR-034` (`recover`, `verify`), `CFG-012`, `DIAG-018` (crash ring), `DIAG-019` (last-good baseline), `DIAG-020` (integrity), `DIAG-021` (incidents across units of work). Incident schema 1.1 (additive: `baseline`, `integrity`); no change to the Record or bundle schemas. |
| 1.0.0-draft.5 | 2026-11-28 | M9 production hardening (ADR-0006). Added `API-021` (process hooks), `CFG-011` (`incident_delivery`), `DIAG-016` (memory bounded in bytes), `DIAG-017` (background delivery), `NFR-MAINT-007` (fork safety), `NFR-MAINT-008` (failure-mode tests). No change to the Record, bundle or incident schemas. |
| 1.0.0-draft.4 | 2026-11-14 | M8 usable evidence. Added `FR-007` (sampling per execution tree), `FR-008` (file sink), §13.2 `FR-030..033` and `DIAG-015` (stored evidence, the command line, the evidence benchmark; ADR-0004), `API-019..020`, `CTX-007`, `CFG-010`, `EXT-008..009`, `NFR-PERF-008` (ADR-0005), `NFR-SEC-007`, `NFR-MAINT-006`. Resolved OQ-5; extended OQ-3; opened OQ-6. No change to the Record, bundle or incident schemas. |
