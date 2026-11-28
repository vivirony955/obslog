# Changelog

All notable changes to obslog are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) (`REL-001`). The Record
schema is versioned independently via `schema_version` (`REL-002`).

## [Unreleased]

## [0.2.0] - 2026-11-28

### Release engineering

- The distribution is named **`obslogger`**: the name `obslog` on PyPI belongs to an
  unrelated project. Install with `pip install obslogger` (extras: `obslogger[yaml]`,
  `obslogger[otel]`); `import obslog` and the `obslog` command are unchanged.
- The release workflow (`REL-013`) refuses a tag that does not match the package version,
  and runs `twine check --strict` on the distributions. Publishing goes through the
  protected `pypi` environment: `v*` tags only, with the maintainer's approval required.
- The workflows use actions that run on Node 24, CI declares read-only permissions and
  reports one aggregate `CI result` check, and docs deploys no longer run concurrently.
- Dependabot keeps the workflow actions and the development tooling current.

### M10 — evidence beyond the process

Specification `PRODUCT.md` 1.0.0-draft.6; decision ADR-0007. Incident schema 1.1.

#### Added
- **Crash ring** (DIAG-018, CFG-012): `obslog.diagnostics.CrashRing`, a sink keeping the
  newest records in a memory-mapped ring file that survives `SIGKILL`, the OOM killer
  and native crashes; checksummed entries, a torn write is skipped; a previous run's ring
  is kept as `.prev`. `read_ring()`, and `python -m obslog recover`, which builds an
  incident per failure plus a `last-moments` snapshot. Config: `crash_ring`,
  `crash_ring_bytes`. Costs about 8 µs per record; opt-in.
- **Last-good baselines** (DIAG-019): the flight recorder samples successful executions
  of each root operation, and each incident's new `baseline` section lists stable values
  that changed, steps not reached and steps never seen before. It names the causal field
  in 8 of 8 evidence-benchmark faults, among 1.2 flagged fields on average.
  `FlightRecorder(baseline=False)` turns it off.
- **Integrity** (DIAG-020): every incident document carries `integrity`, a SHA-256 of its
  canonical form, or an HMAC-SHA256 with `IncidentDirectory(key=...)` /
  `OBSLOG_INCIDENT_KEY`. `verify_incident()` and `python -m obslog verify`.
- **Incidents across services** (DIAG-021): `watch_incidents()` collects the ids of the
  incidents a block raised; `ASGICorrelationMiddleware(incident_header=...)` names a
  request's incident in its response; `obslog.integrations.downstream_incident()` links
  it on the caller's side.
- **Evidence drills** (FR-024): `obslog.testing.drill()` fails each `operation()` scope
  in turn and reports which incident would lack a field you need.

#### Changed
- Incident documents are `incident_version` 1.1 and about 100 tokens larger on the
  evidence benchmark (1,358 → 1,461): the `baseline` and `integrity` sections.
- The evidence benchmark also reports whether the baseline names the cause.

### M9 — production hardening

Specification `PRODUCT.md` 1.0.0-draft.5; decision ADR-0006.

#### Added
- **Memory bounded in bytes** (DIAG-016): `FlightRecorder(max_bytes=32 MB)` by default,
  enforced like `max_records`; each record is weighed once, outside the lock, with
  bounded work whatever it holds. `stats()` gains `bytes`. `max_bytes=None` turns it
  off. Costs 0.4–1.5 µs per retained record.
- **Background incident delivery** (DIAG-017, CFG-011): `FlightRecorder(delivery=
  "background")` runs handlers on one recorder-owned thread, keeps each incident's two
  deliveries in order, settles windows that pass while nothing is emitted, bounds its
  queue (`undelivered` counts overflow; `pending` is a gauge), and never keeps an
  abandoned recorder alive. Config: `incident_delivery` (`OBSLOG_INCIDENT_DELIVERY`).
- **`obslog.install_hooks()`** (API-021): records uncaught exceptions (program and
  threads) and, on `SIGTERM`, records the signal and shuts the provider down before the
  signal takes effect — so `docker stop` no longer loses buffered records. Opt-in;
  returns a function that restores the previous hooks.
- **Fork safety** (NFR-MAINT-007): one fork hook for the package. In a forked child the
  provider reports the child's `process.pid`, `Batching` starts with an empty buffer
  and its own flusher, the recorder starts empty, and every lock is renewed.
  `File("app-{pid}.jsonl")` gives each process its own file.
- `IncidentDirectory(fsync=True)` for documents that must survive a power loss.
- `Batching.stats()`: `buffered`, `batches`, `delivered`, `dropped`.
- Failure-mode tests (NFR-MAINT-008): a full disk, a hard kill after a failure, a stop
  signal with and without the hooks, an uncaught exception, a 32-thread storm. The
  production guide's "What survives what" table states their results.
- Benchmarks: the cost of the byte bound, and the recorder under eight contending
  threads (no convoy: 16,000 emits take the same time from one thread or eight).

#### Changed
- `IncidentDirectory` lists its directory every 32 writes instead of on every write,
  and prunes from an index in between; processes sharing one directory keep it within
  `max_files` plus the few written since a listing.
- `Batching.flush()` and `close()` now pass on to the sink they wrap (`close` through
  `close` or `shutdown`), as other wrapper sinks do. Previously `obslog.shutdown()`
  left a batched `File` open.
- The flight recorder's failure notices are rate limited like the provider's.

#### Fixed
- Every worker of a pre-fork server reported its master's `process.pid`, so
  `find_incidents` and `python -m obslog` replayed all workers' records as one process.
- `Batching` was never garbage-collected: its `atexit` registration and its flusher
  thread held it for the life of the process. Records in a batch the downstream sink
  refused were lost without being counted.
- With `dedup_interval=0`, two triggers racing on different threads could still
  suppress an incident, because records are timestamped before the recorder's lock.

### M7 and M8

Two milestones since 0.1.0: **M7 — incident evidence** (the flight recorder) and
**M8 — usable evidence** (stored logs, redaction inside text, a faster core, lifecycle,
integrations). Specification: `PRODUCT.md` 1.0.0-draft.4; decisions: ADR-0002..0005.

### Added
- **Flight recorder** (CTX-006, SCHEMA-009, DIAG-009..014, CFG-009, NFR-PERF-007;
  ADR-0002, ADR-0003):
  - `obslog.diagnostics.FlightRecorder`: a sink that retains every record in bounded
    memory per execution tree and forwards only records at or above a live level. When
    a record triggers (`ERROR` and above by default, or any predicate — for example a
    slow operation) it releases that tree's retained records downstream, in emission
    order, ahead of the trigger, keeps the tree verbose for a `linger` window, and
    raises an incident. The provider level becomes the capture level.
  - `obslog.diagnostics.Incident` and the incident document, with a published schema of
    its own (`schemas/obslog.incident.schema.json`): each record once, an outline of the
    execution tree that refers to records by index and marks each scope `ok`, `error` or
    still `open`, the trigger index and failing path, the `error_code`s present, the
    resource stated once, and counts of what limits dropped. About half the size of the
    equivalent bundle. Delivered at the trigger (`final=False`, so it survives a crash)
    and again once the tree has settled (`final=True`), under one `incident_id`.
  - `obslog.diagnostics.IncidentDirectory`: a handler writing each incident to its own
    file, atomically, in a bounded directory.
  - Storm safety: triggers are coalesced per tree, incidents de-duplicated per
    fingerprint and rate limited globally; memory is bounded in total and per tree; what
    those limits drop is reported (`truncated`, `suppressed`, `FlightRecorder.stats()`).
    Handler, predicate and live-sink failures are isolated.
  - `FlightRecorder.snapshot()` returns retained evidence on demand (unhandled
    exceptions, signals, support requests).
  - Configuration without code: `capture_level` and `incident_dir`
    (`OBSLOG_CAPTURE_LEVEL`, `OBSLOG_INCIDENT_DIR`).
- **`root_execution`** (Record schema 1.1; CTX-006, SCHEMA-009, ADR-0002): records in a
  nested scope name the root of their execution tree, so a unit of work can be grouped
  from any single record — including while enclosing scopes are still running, when
  parent links are not yet connected. A root omits it. Maintained by `operation()`,
  normalized by `obslog.testing.snapshot`, exported by `record_to_otel`.
- **Stored evidence** (FR-030..033; ADR-0004):
  - `Record.from_dict`, and `obslog.diagnostics.read_records`: read JSON lines back into
    Records, tolerating blank lines, lines from other programs, a collector's prefix
    (`kubectl logs --timestamps`, CRI) and Docker's `json-file` wrapper.
  - `obslog.diagnostics.find_incidents`: replay stored records through the flight
    recorder's analysis; deterministic, and per process.
  - `obslog.diagnostics.summarize`: counts by level, event and `error_code`, and the
    execution trees that failed.
  - A command line, `python -m obslog` / `obslog`: `summary`, `incidents`, `incident`,
    `validate`. Reads files or standard input; standard library only.
- **Evidence benchmark** (DIAG-015): `evals/evidence.py` injects eight faults visible
  only in a `DEBUG` record and measures where that record ends up. Result: present in
  0 of 8 `INFO` logs, 8 of 8 `DEBUG` logs (about 66,600 tokens), 8 of 8 incidents (about
  1,360 tokens). Deterministic, needs no model, asserted by a test; `--agent CMD` puts
  the same evidence to an agent of yours.
- **Redaction inside text** (NFR-SEC-007): `Redact` now also masks its keys where they
  appear in a string as `key=value` or `"key": "value"`, and any `patterns` you supply —
  in `message`, `error.message`, `error.stack`, `tags` and every string in `metadata`
  and `hint`. `obslog.processors.SECRET_PATTERNS` covers credential shapes recognizable
  on sight (HTTP `Authorization` values, JSON Web Tokens, PEM private keys, credentials
  in URLs). Config: `redact_secrets` (`OBSLOG_REDACT_SECRETS`).
- **Lifecycle and failure policy** (API-020, NFR-MAINT-006): `Telemetry.flush()` /
  `shutdown()` and `obslog.flush()` / `obslog.shutdown()`; `on_error` callback receiving
  the sink, the exception and the record; `Telemetry.stats()`. `Multi` and `Pipeline`
  pass `flush`/`close` on to the sinks they wrap.
- **`obslog.sinks.File`** (FR-008): JSON lines in a file, rotated by size, with
  `emit_batch` for `Batching`. Config: `sink: file`, `path`, `max_bytes`, `backups`
  (`OBSLOG_PATH`, `OBSLOG_MAX_BYTES`, `OBSLOG_BACKUPS`).
- **`obslog.propagate`** (CTX-007): carry the ambient context into work handed to
  another thread.
- **OpenTelemetry trace context** (EXT-008): `OTelTraceContext`, a processor that stamps
  records with the active span's trace and span ids.
- **ASGI** (EXT-009): the middleware accepts a W3C `traceparent` header, and with
  `access_log=True` scopes each request as an `http.request` operation carrying method,
  path, status and duration — which lets an incident settle when the request ends.
- **Caller capture** (NFR-PERF-004, previously unimplemented): `capture_caller=True`
  fills `function` and `caller` with the source location of the log call, seeing
  through the SDK, `contextlib` and the `logging` bridge. Config: `capture_caller`.
- Property-based tests (`FR-023`, previously unmet): serialization is always strict and
  deterministic, the formatter and the reader round-trip, redaction never leaks a
  denylisted key or a token embedded in text, and the flight recorder holds its
  guarantees over arbitrary interleavings.
- Published-schema conformance tests: emitted records, bundles and incidents are
  validated against `schemas/`, and the Record dataclass is checked against its schema.
  `jsonschema` joins the `dev` extra.
- Documentation: guides for the flight recorder, stored logs, redaction and production;
  "Where obslog fits", "obslog and other tools" and the evidence benchmark; a rewritten
  README and tutorial; `examples/flight_recorder.py`.

### Changed
- **An enabled emit is about four times faster** (NFR-PERF-008, ADR-0005): 15.9 µs to
  3.6 µs for a three-field record, 3.4–5.2× across call shapes, 2× for an operation
  scope (interleaved A/B, one machine). Records store only the fields that are set, the
  default clock formats the second once, and processors pass on records they did not
  change. A record that is *retained* takes more memory than before — about 0.8 KB
  rather than 0.35 KB — which is the trade ADR-0005 documents.
- Record `schema_version` is now `"1.1"`. The change is additive; golden snapshots that
  include nested operations gain a `root_execution` field.
- Timestamps from the default clock always carry six fractional digits, so they have
  one width and sort as text (previously omitted when zero).
- `Sample` decides per execution tree instead of per record (FR-007): an execution that
  is kept is kept whole, and every process reaches the same verdict. Records outside
  any execution are still sampled one by one.
- `Redact` masks inside text by default; pass `scan_text=False` for the previous
  behaviour. It returns the record unchanged when nothing matched.
- A failing sink is reported at most once every five seconds per sink, with a count,
  instead of once per record. Replacing a provider's sinks flushes the old ones.
- `OTelExporter` exports the event name as the log record's event name.
- JSON output is always strictly valid: non-finite floats are written as the strings
  `"NaN"`, `"Infinity"` and `"-Infinity"` instead of bare tokens.
- `tags` are unique (the published schema always required it), and tags given as a set
  are sorted.
- Identifiers the ASGI middleware takes from request headers are stripped of whitespace
  and control characters and capped at 128 characters.

### Fixed
- `OTelExporter` exported every record with a zero trace id and span id, so nothing was
  correlated with its trace. W3C ids are now carried; a record without them is left to
  the OpenTelemetry SDK, which attaches the active span.
- A sink failing behind processors starved the sinks after it: with processors
  configured, sinks sit behind a `Multi`, which stopped at the first failure. Every
  sink now receives the record.
- A `lazy()` field that raised propagated into the caller (API-019). The field now
  records the failure.
- A mapping passed as `error=` was emitted as given, which could violate the published
  schema; a non-exception, non-mapping `error` was silently dropped. Both are now
  shaped into a conforming `error` object, and nothing is lost: extra keys move to
  `metadata` as `error.<key>`.
- A record whose metadata held mixed-type dictionary keys or a circular reference was
  dropped by `JsonFormatter` with only a stderr notice. It is now serialized.
- Serialized output could differ between runs for the same input (`SCHEMA-005`,
  `DIAG-004`): the fallback for unencodable values embedded a memory address, and tags
  given as a set followed hash order.
- `Batching`'s background flusher stopped permanently after the first downstream error,
  silently ending interval flushes. The failure is now reported and isolated
  (`NFR-MAINT-004`).
- `Redact` rebuilt every record that had metadata, whether or not anything was masked.

## [0.1.0] - 2026-06-27

First public release: feature-complete for 1.0 (milestones M0–M6).

### Added
- M0 foundation: `PRODUCT.md` (v1.0 specification / RFC), `ADR-0001` (architecture
  decision), the published Record JSON Schema, packaging (`pyproject.toml`), CI
  skeleton, and project governance files.
- **M1 logging MVP** (FR-001..006, API-001..018, CTX-001..005, CFG-006):
  - Immutable `Record` data contract and `Level` model (OpenTelemetry-aligned
    severity numbers).
  - `Logger` facade: `get_logger`, level methods, `bind`/`try_unbind`, generic
    `log`, lazy fields, and `operation()` scopes (auto duration + causal linkage).
  - Ambient correlation via `contextvars` (`obslog.context`) and the `Telemetry`
    provider with an explicit, in-place-reconfigurable default and isolated
    providers.
  - Sinks (`Stream`, `Memory`, `Null`, `Multi`) and formatters (`json`, `console`)
    with a zero-config default (console on a TTY, deterministic JSON otherwise).
  - Public test helpers (`obslog.testing`): `MemorySink`, `NullSink`, `capture()`,
    `null_logger()`, and deterministic `FrozenClock` / `SequentialIds`.
  - 32 tests, 98% coverage; ruff + strict mypy clean; builds as a zero-dependency
    wheel shipping `py.typed`.
- **M2 configuration + processors** (CFG-001..008, FR-004, NFR-SEC-001..002):
  - Processor pipeline: the `Pipeline` sink runs an ordered, typed processor stage
    before the formatter/exporter; the provider composes it automatically when
    processors are configured (redaction therefore runs before any exporter).
  - Processors: `Redact` (recursive, case-insensitive key denylist over `metadata`
    and `hint`), `Sample` (probabilistic head sampling that always keeps errors),
    and `Enrich` (static metadata).
  - Configuration: a typed `Config` schema with object, environment (`OBSLOG_*`),
    and YAML/JSON file loaders sharing one validation path; precedence is
    defaults < file < env < overrides. New entry points `configure_from_mapping`,
    `configure_from_env`, and `configure_from_file`. YAML is an optional extra.
  - 62 tests, 98% coverage; ruff + strict mypy clean.
- **M3 AI-native diagnostics** (DIAG-001..008, FR-021..022):
  - `obslog.diagnostics`: an application-owned `CodeRegistry`/`ErrorCode` (the SDK
    defines no codes), a `CheckCodes` processor that validates `error_code` against a
    registry and can annotate `hint` from it, and a `hint()` helper.
  - Diagnostic-bundle exporter: `build_bundle` / `bundle_to_json` / `BundleSink`
    serialize a correlated execution subtree (flat ordered records + a causal
    `executions` tree) deterministically; redaction is achieved by composing `Redact`
    before the bundle sink. Published schema `schemas/obslog.bundle.schema.json`.
  - Snapshot testing in `obslog.testing`: `snapshot` / `snapshot_json` /
    `normalize_record` normalize volatile fields (timestamps, ids, durations,
    host/pid, stacks) while preserving correlation structure.
  - 80 tests, 97% coverage; ruff + strict mypy clean.
- **M4 performance** (NFR-PERF-001..006):
  - `obslog.sinks.Batching`: buffers records and flushes downstream by size and/or on
    a background interval (prefers a downstream `emit_batch`); flushes on `close()`,
    context-exit, and `atexit`. An optional sink concern; the core `Sink` contract is
    unchanged.
  - Hot-path optimization: `resource` is shared by reference instead of copied per
    record.
  - Committed benchmark suite (`tests/benchmarks/`, `pytest-benchmark`), deselected by
    default and run in a dedicated CI job. Measured: disabled emit is ~35× cheaper than
    enabled emit, confirming the level gate.
  - Performance Guide (`docs/guides/performance.md`).
  - 86 tests, 97% coverage; ruff + strict mypy clean.
- **M5 plugins & integrations** (EXT-001..007, NFR-COMPAT-002..003):
  - `Exporter` protocol added to the extension points.
  - `obslog.plugins`: entry-point `discover(group)` and a `Registry` for named
    components (`obslog.sinks` / `obslog.processors` / `obslog.exporters`).
  - `obslog.integrations` (dependency-free): the stdlib `logging` bridge
    (`LoggingSink` obslog→logging, `ObslogHandler` logging→obslog, with level maps)
    and `ASGICorrelationMiddleware` (per-request correlation for any ASGI app —
    FastAPI/Starlette — with no framework import).
  - `obslog.integrations.opentelemetry` (`obslog[otel]` extra): `record_to_otel`
    lossless mapping (severities are already OTel-aligned) and `OTelExporter`,
    validated end-to-end against the OTel SDK.
  - Plugin & Integration Guide (`docs/guides/plugins.md`).
  - 99 tests + 4 benchmarks, 96% coverage; ruff + strict mypy clean; core remains
    zero-dependency (all integrations behind extras).
- **M6 docs & release engineering** (DOC-001..006, REL-001..013, NFR-SEC-005):
  - MkDocs (Material + mkdocstrings) site organized by Diátaxis: home, getting-started
    tutorial, configuration/migration/plugins/performance guides, architecture &
    AI-diagnostics explanations, ADR index, and a generated API reference. Builds under
    `mkdocs build --strict`.
  - API stability reference enumerating the frozen 1.0 public surface and the
    versioning/deprecation policy; human-readable Record schema reference.
  - Release automation: `release.yml` (build, CycloneDX SBOM, Sigstore build-provenance
    attestation, PyPI Trusted Publishing via OIDC) and `docs.yml` (strict build +
    GitHub Pages deploy). `docs` extra added.
  - Resolved spec open questions OQ-1..OQ-4.
