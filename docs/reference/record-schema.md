# Record schema

The Record is obslog's central data contract. The canonical, machine-readable schema is
published at `schemas/obslog.record.schema.json`; the diagnostic bundle schema is at
`schemas/obslog.bundle.schema.json` and the incident document schema at
`schemas/obslog.incident.schema.json`. This page is the human-readable companion. The
current Record schema version is **1.1**.

Fields split into **reserved** (a frozen, well-known set — the semantic conventions) and
the **open `metadata` namespace** owned by the application. The SDK carries but never
interprets application data (`PRIN-002`, `SCHEMA-002`).

| Field | Type | Notes |
|---|---|---|
| `schema_version` | string | Record schema version (independent of the package version). |
| `timestamp` | string | UTC, ISO-8601. |
| `timestamp_monotonic_ns` | int | Monotonic reading for ordering/duration. |
| `event` | string | Stable dotted name (e.g. `order.completed`). |
| `message` | string | Optional human text; never a join key. |
| `level` / `severity_number` / `severity_text` | string / int / string | OpenTelemetry-aligned. |
| `component` / `module` / `function` | string | Subsystem / module / function. |
| `caller` | object | `{file, line, function?}` — set, with `function`, when `capture_caller` is on (stack inspection cost). |
| `execution_id` / `request_id` / `trace_id` / `span_id` / `parent_execution` | string | Correlation. |
| `root_execution` | string | Root of the record's execution tree; absent when the record's own execution is the root, so the group key is `root_execution` if present, else `execution_id`. *Since 1.1.* |
| `operation` / `phase` | string | From `operation()` or explicit. |
| `duration_ns` | int | Operation duration. |
| `error` | object | `{type, message, stack?, code?}` and nothing else. An exception is rendered with its traceback; a mapping passed as `error` keeps these keys and its other keys move to `metadata` as `error.<key>`; any other value becomes the `message`. |
| `error_code` | string | Stable, namespaced identifier (AI join key). |
| `tags` | array<string> | Flat labels. |
| `metadata` | object | Arbitrary app-defined data (the open namespace). |
| `hint` | object | App-supplied diagnostic hint, carried verbatim. |
| `resource` | object | `service.name`, `service.version`, `deployment.environment`, `host.name`, `process.pid`. |

## Severity mapping

| Level | `severity_number` |
|---|---|
| `TRACE` | 1 |
| `DEBUG` | 5 |
| `INFO` | 9 |
| `WARNING` | 13 |
| `ERROR` | 17 |
| `CRITICAL` | 21 |

## Evolution rules

- Within schema major version 1, only additive changes (new optional fields) are
  permitted (`SCHEMA-008`).
- Removing, renaming, or retyping a reserved field requires a schema major bump and an
  ADR.
- Serialization is deterministic (sorted keys) for identical inputs (`SCHEMA-005`) and
  always strictly valid JSON.

| Version | Change |
|---|---|
| 1.0 | Initial schema. |
| 1.1 | Added optional `root_execution` (`SCHEMA-009`, [ADR-0002](../adr/ADR-0002-root-execution.md)). |

A consumer should accept any `1.x` record and ignore reserved fields it does not know
(`SCHEMA-006`). obslog's own reader does: `Record.from_dict`, `read_records` and
`python -m obslog validate` accept any `1.x` record and name the field when one is
missing or has the wrong type.

## Conventions a consumer can rely on

- **Execution tree.** A record's tree is `root_execution` if present, otherwise
  `execution_id`. Group by that key; do not rebuild trees by following
  `parent_execution`, which is not connected while a scope has yet to emit.
- **Completion record.** The record that ends an `operation()` scope has `event` equal
  to `operation` and carries `duration_ns`. It is `ERROR` when the scope raised.
- **Timestamps.** `timestamp` is UTC ISO-8601. From the default clock it always has six
  fractional digits, so timestamps sort as text; a custom clock may omit them.
  `timestamp_monotonic_ns` orders records within one process and is meaningless across
  processes.
- **Emitted records conform.** Everything the SDK emits validates against the published
  schema; the test suite checks it.
