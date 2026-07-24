# Changelog

All notable changes to obslog are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the project follows
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) (`REL-001`). The Record
schema is versioned independently via `schema_version` (`REL-002`).

## [Unreleased]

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
