# Working with Stored Logs

Evidence usually outlives the process that wrote it. It is in a file on a device, in a
container's log, in an export from your log store — and you want an incident out of it
now, on your laptop. `python -m obslog` does that (PRODUCT.md §13.2, `FR-030..033`).

It needs nothing but obslog: no backend, no agent, no change to the service that wrote
the logs.

## The command line

```bash
python -m obslog summary   app.jsonl                 # what is in here, and what failed
python -m obslog incidents app.jsonl -o incidents/   # one evidence document per failure
python -m obslog incident  app.jsonl -e <id>         # the document for one execution
python -m obslog validate  app.jsonl                 # is every line a valid record
```

Installed, the same commands are available as `obslog …`. With no file, or `-`, records
are read from standard input:

```bash
kubectl logs deploy/checkout --since=1h | python -m obslog summary
docker logs checkout 2>&1 | python -m obslog incidents -o incidents/
```

### `summary`

```text
records   44
trees     6
levels    DEBUG=14  INFO=18  ERROR=12
codes     GATEWAY_TIMEOUT=4
top events
         6  order.received
         6  cart.loaded
         ...
failed executions: 4
  2026-11-12T15:02:00.907818+00:00  18e7…76e1  charge  error_code=GATEWAY_TIMEOUT  records=7  errors=3
```

A *tree* is an execution tree: one unit of work. Each failed execution is listed with
the event and time of its first error and the `error_code` it carries. The id at the
start of a line is what `incident -e` takes. `--json` prints the same as JSON.

### `incidents`

Replays the records through the flight recorder's analysis and reports every incident:

```text
incident-000001  2026-11-12T15:02:00.907818+00:00  charge:TimeoutError  records=7  root=18e7…76e1  error_codes=GATEWAY_TIMEOUT
4 incident(s), written to incidents/
```

| Option | Effect |
|---|---|
| `-o DIR` | write one JSON document per incident (existing files are never removed) |
| `--json` | print the documents instead, one per line — for piping to an agent |
| `--trigger LEVEL` | what marks a failure (default `ERROR`) |
| `--slower-than SECONDS` | also treat an operation slower than this as a failure |
| `--linger SECONDS` | how long after a failure records still belong to its incident (10) |
| `--max-records N` | most records in one document (500) |
| `--indent N` | pretty-print the documents |

Unlike a live recorder, nothing is withheld: every failure is reported, however often
it repeats. The same input always produces the same documents, ids included.

### `incident`

Builds the document for one execution tree, whether or not anything in it failed — for
a request a user complained about, or a slow one. Pass any execution id in the tree.

### `validate`

Checks every line against the Record schema and exits non-zero if any is invalid:

```text
app.jsonl:17: field 'severity_number' must be an integer, got str
43 valid record(s), 1 invalid line(s)
```

Use it in CI to keep another producer honest — the schema is language-neutral, so a
service in another language can emit the same JSON and use these tools.

### `recover`

Builds incidents from [crash rings](crash-ring.md) — the files a killed process leaves
behind — plus one `last-moments` snapshot per ring, of its newest records:

```bash
python -m obslog recover /var/lib/app/black-box-*.ring -o incidents/
```

### `verify`

Checks the `integrity` section of incident documents:

```bash
python -m obslog verify incidents/*.json
python -m obslog verify incidents/*.json --key-env OBSLOG_INCIDENT_KEY --require-key
```

Each document is `verified` (its HMAC matches the key), `intact` (its digest matches),
`mismatch` (it was changed, or the key is wrong), `needs-key` or `unsealed`. The exit
status is 1 if any is a `mismatch` — or, with `--require-key`, anything but `verified`;
with `--strict`, also `needs-key` and `unsealed`.

### What it accepts

Real log streams are shared and wrapped, so by default the reader is lenient:

- blank lines and lines that are not obslog records are skipped;
- a prefix in front of the JSON object is ignored — `kubectl logs --timestamps`, the
  CRI log format (`2026-… stdout F {…}`);
- Docker's `json-file` wrapper (`{"log": "…", "stream": …}`) is unwrapped.

`--strict` turns any line that is not a valid record into an error naming the line.

## In Python

The same functions are public in `obslog.diagnostics`:

```python
from obslog.diagnostics import find_incidents, read_records, summarize

records = list(read_records("app.jsonl"))  # a path, or any iterable of lines or dicts

for incident in find_incidents(records, linger=5):
    print(incident.fingerprint, incident.root, len(incident.records))
    send_to_agent(incident.to_json())

print(summarize(records)["failed"])
```

`find_incidents` passes its options to `FlightRecorder`, so a custom trigger or
fingerprint works offline exactly as it does live:

```python
slow = find_incidents(records, trigger=lambda r: (r.duration_ns or 0) > 2_000_000_000)
```

`read_records` accepts the rows of a log-store query just as well as a file — anything
that yields lines or decoded objects.

## What an offline incident can and cannot hold

A replay is only as good as what was stored. If the service shipped `INFO`, an offline
incident holds `INFO` and above for the failed execution: its structure, its errors,
its `error_code`s — not the `DEBUG` detail. That detail is captured by running the
[flight recorder](flight-recorder.md) in the service, which ships it only for
executions that fail.

Records of different processes are replayed separately, told apart by their
`resource`. Set `service.name` and let obslog fill in the host and process id, and a
merged stream from many instances replays correctly.
