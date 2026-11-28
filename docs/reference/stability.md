# API Stability

obslog follows [Semantic Versioning](https://semver.org) (`REL-001`). The Record schema
is versioned independently via `schema_version` (`REL-002`).

## What is public

Public API is exactly the symbols re-exported from `obslog` and these documented
submodules (`API-017`):

| Namespace | Public surface |
|---|---|
| `obslog` | `get_logger`, `configure`, `configure_from_file`, `configure_from_env`, `configure_from_mapping`, `context`, `propagate`, `new_id`, `lazy`, `flush`, `shutdown`, `install_hooks`, `Logger`, `Level`, `Telemetry`, `Lazy` |
| `obslog.sinks` | `Stream`, `File`, `Memory`, `Null`, `Multi`, `Pipeline`, `Batching` |
| `obslog.formats` | `json`, `console`, `JsonFormatter`, `ConsoleFormatter` |
| `obslog.processors` | `Redact`, `Sample`, `Enrich`, `SECRET_PATTERNS` |
| `obslog.diagnostics` | `CodeRegistry`, `ErrorCode`, `UnknownErrorCode`, `CheckCodes`, `hint`, `build_bundle`, `bundle_to_json`, `BundleSink`, `FlightRecorder`, `Incident`, `IncidentDirectory`, `read_records`, `find_incidents`, `summarize`, `CrashRing`, `read_ring`, `verify_incident`, `watch_incidents` |
| `obslog.testing` | `MemorySink`, `NullSink`, `capture`, `null_logger`, `FrozenClock`, `SequentialIds`, `snapshot`, `snapshot_json`, `normalize_record`, `drill`, `DrillReport`, `DrillResult`, `DrillFault` |
| `obslog.integrations` | `LoggingSink`, `ObslogHandler`, `ASGICorrelationMiddleware`, `downstream_incident` |
| `obslog.integrations.opentelemetry` | `OTelExporter`, `OTelTraceContext`, `record_to_otel` |
| `obslog.plugins` | `discover`, `Registry` |
| command line | `python -m obslog` / `obslog`: `summary`, `incidents`, `incident`, `validate`, `recover`, `verify` |

Anything with a leading underscore, and anything not listed above, is private and may
change without notice. That includes the modules under `obslog.core` and `obslog.api`
other than through the names above, and `Record._of` / `Record._evolve`.

A `Record` reaches your code through sinks and processors. Its fields and
`Record.to_dict()` / `Record.from_dict()` are stable; how an instance stores its fields
is not — read them as attributes, never through `__dict__`.

## Guarantees at 1.0

- The public API surface above is **frozen** for the 1.x series: no breaking changes
  except in a major (2.0) release (`REL-003`).
- The reserved Record fields, their names, and their types are frozen (`SCHEMA-001`);
  the schema evolves only additively within schema major version 1 (`SCHEMA-008`). It
  is currently 1.1 (`root_execution` was added; see the
  [Record schema](record-schema.md)).
- The diagnostic bundle and the incident document each have a published schema and a
  version of their own, independent of the Record schema. The incident document is at
  1.1 (`baseline` and `integrity` were added).
- Extension protocols (`Sink`, `Processor`, `Formatter`, `Exporter`,
  `ContextExtractor`, `Clock`, `IdGenerator`) are stable contracts.
- The command line's commands, options and exit codes are stable; the exact text it
  prints for people is not — use `--json` in scripts.

## Deprecation policy

Deprecations ship with a documented migration path and a deprecation period (at least
one minor release) before removal (`REL-004`). Deprecated APIs emit a `DeprecationWarning`.

## Pre-1.0

While the version is `0.x`, the public API may still change; such changes are called out
in the [changelog](https://github.com/vivirony955/obslog/blob/main/CHANGELOG.md). Pin
the version you depend on.
