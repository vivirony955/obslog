# Configuration Guide

obslog runs with **zero configuration** (`CFG-001`, `CFG-006`): the first
`get_logger` installs a sane default — `INFO` level, a console formatter on a TTY and
JSON otherwise, writing to stderr. Configure it when you need more.

## Precedence

From highest priority to lowest (`CFG-002`):

1. Runtime overrides (keyword arguments to `configure_*`)
2. Environment variables (`OBSLOG_*`)
3. Config file (YAML or JSON)
4. Built-in defaults

## In code

```python
import obslog
from obslog.processors import Redact
from obslog.sinks import Stream

obslog.configure(
    level="INFO",
    sinks=[Stream(format=obslog.formats.json())],
    processors=[Redact(["password", "token"])],
    resource={"service.name": "checkout", "deployment.environment": "prod"},
)
```

`configure()` reconfigures the default provider in place, so loggers already obtained
from `get_logger` observe the change. It is a full replace, not a merge: options you do
not pass return to their defaults, and the sinks being replaced are flushed first.

| Option | Meaning |
|---|---|
| `level` | Threshold below which nothing is built. With a flight recorder, the capture level. |
| `sinks` | Where records go. |
| `processors` | Ordered transforms in front of every sink; put `Redact` first. |
| `resource` | Attributes describing the emitting entity (`service.name`, …). |
| `on_error` | `(sink, exception, record)` callback for a failing sink, instead of the stderr notice. |
| `capture_caller` | Record each log call's source location (`function`, `caller`). Off by default. |
| `clock`, `id_generator` | Injectable for deterministic tests. |

For isolation (libraries, tests) build a separate provider — it takes the same options:

```python
telemetry = obslog.Telemetry(level="DEBUG", sinks=[obslog.sinks.Memory()])
log = telemetry.get_logger("mylib")
```

## From a file

```python
obslog.configure_from_file("observability.yaml")  # or .json
```

```yaml
level: INFO
format: json            # auto | json | console
sink: stderr            # stderr | stdout | file
redact: [password, token, secret]
redact_secrets: true    # also mask recognizable credential shapes
resource:
  service.name: checkout
  deployment.environment: prod
```

YAML support requires the extra: `pip install "obslog-sdk[yaml]"` (`CFG-008`). JSON works
with no extra.

### Writing to a file

```yaml
sink: file
path: /var/log/checkout/app.jsonl
max_bytes: 10000000     # rotate at 10 MB; 0 (the default) never rotates
backups: 5              # keep app.jsonl.1 … app.jsonl.5
```

The file holds one JSON line per record, which is what `python -m obslog` reads back.
Give each process its own path: `{pid}` in it is replaced by the process id, also in
each worker a pre-fork server forks (`path: /var/log/checkout/app-{pid}.jsonl`).

### The flight recorder

Two keys switch on the [flight recorder](flight-recorder.md) (`CFG-009`):

```yaml
level: INFO            # shipped as it happens
capture_level: DEBUG   # retained in memory, released when an execution fails
incident_dir: /var/log/checkout/incidents   # one evidence document per failure
incident_delivery: background   # optional: run handlers off the request's thread
```

Two more, for the evidence's life after the process:

```yaml
crash_ring: /var/lib/checkout/black-box-{pid}.ring   # survives a kill; see the guide
crash_ring_bytes: 4194304
# incident_key: set OBSLOG_INCIDENT_KEY instead of writing a secret into a file
```

`capture_level` must be at or below `level`. Neither key can be combined with
`sample_rate`: sampling would discard the evidence the recorder retains.

## From the environment

```python
obslog.configure_from_env()
```

| Variable | Config key | Meaning |
|---|---|---|
| `OBSLOG_LEVEL` | `level` | level name |
| `OBSLOG_FORMAT` | `format` | `auto` / `json` / `console` |
| `OBSLOG_SINK` | `sink` | `stderr` / `stdout` / `file` |
| `OBSLOG_PATH` | `path` | file to append to, with `sink=file` |
| `OBSLOG_MAX_BYTES` | `max_bytes` | rotate the file at this size |
| `OBSLOG_BACKUPS` | `backups` | rotated files to keep |
| `OBSLOG_REDACT` | `redact` | comma-separated keys to mask |
| `OBSLOG_REDACT_SECRETS` | `redact_secrets` | `true` to mask credential shapes |
| `OBSLOG_SAMPLE_RATE` | `sample_rate` | fraction of execution trees to keep |
| `OBSLOG_CAPTURE_LEVEL` | `capture_level` | flight recorder: level retained in memory |
| `OBSLOG_INCIDENT_DIR` | `incident_dir` | flight recorder: directory for incident documents |
| `OBSLOG_INCIDENT_DELIVERY` | `incident_delivery` | `inline` / `background` |
| `OBSLOG_INCIDENT_KEY` | `incident_key` | key to seal incident documents with (HMAC) |
| `OBSLOG_CRASH_RING` | `crash_ring` | ring file that survives a kill |
| `OBSLOG_CRASH_RING_BYTES` | `crash_ring_bytes` | its size |
| `OBSLOG_CAPTURE_CALLER` | `capture_caller` | `true` to record source locations |
| `OBSLOG_SERVICE_NAME` | `resource["service.name"]` | |
| `OBSLOG_ENV` | `resource["deployment.environment"]` | |

Flags accept `true`/`false`, `1`/`0`, `yes`/`no`, `on`/`off`.

## Processors

`redact` and `sample_rate` install processors that run inside the sink pipeline
*before* any formatter, exporter or flight recorder (`NFR-SEC-002`). Compose them
explicitly for full control:

```python
from obslog.processors import SECRET_PATTERNS, Enrich, Redact, Sample

obslog.configure(
    processors=[
        Redact(["password"], patterns=SECRET_PATTERNS),
        Enrich(region="eu-west-1"),
        Sample(0.1),  # keeps one execution tree in ten, whole; always keeps errors
    ],
    sinks=[Stream()],
)
```

- **`Redact`** masks by key, inside text, and by pattern — see the
  [Redaction guide](redaction.md).
- **`Sample`** decides per execution tree, not per record, so an execution that is kept
  is kept whole. To keep the executions that *fail* rather than a random share, use the
  flight recorder instead.
- **`Enrich`** adds constant fields to `metadata`.

## Lifecycle

```python
obslog.flush()  # deliver what sinks are holding: batches, open incidents
obslog.shutdown()  # flush, then close files, threads and connections
```

Call one before a process stops without a clean exit, or let `obslog.install_hooks()`
do it on `SIGTERM`. See the [Production checklist](production.md).

## Validation

Invalid values fail fast with actionable messages (`CFG-007`): an unknown level lists
the valid names, `sink: file` without a `path` says what is missing, an unknown key
lists the keys that exist.
