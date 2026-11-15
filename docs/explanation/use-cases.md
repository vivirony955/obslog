# Where obslog fits

obslog earns its place wherever two things are true: a failure has to be explained
after the fact, and shipping every detail all the time is not an option. This page
goes through the settings where that holds, with the configuration each one needs.

Every recipe below is the same three ideas in a different arrangement: scope a unit of
work as an execution, retain its detail, and get an incident when it fails.

## Services behind an observability platform

**The situation.** You pay per gigabyte, so production runs at `INFO`. When a request
fails, the records that would explain it were never emitted.

**The setup.** Keep shipping what you ship; add detail only for what fails.

```yaml
level: INFO
capture_level: DEBUG
incident_dir: /var/log/checkout/incidents
redact: [password, token, authorization, card]
redact_secrets: true
```

```python
from obslog.integrations import ASGICorrelationMiddleware

app.add_middleware(ASGICorrelationMiddleware, access_log=True)
```

**What you get.** The stream your collector already reads carries the full `DEBUG`
trail for each failed request and nothing extra for the rest — 81% less volume than
always-on `DEBUG` in our measurement. `access_log=True` makes each request a root
execution with an explicit end, so its incident is complete the moment the request
finishes. If the service is traced with OpenTelemetry, add `OTelTraceContext` and every
record and incident carries the trace id
([how](comparison.md#opentelemetry)).

## Edge devices, gateways and on-premise appliances

**The situation.** A machine on a factory floor, in a vehicle or in a customer's rack.
No collector, an unreliable link or none, a disk you must not fill, and no chance to
reproduce the problem.

**The setup.** Everything stays on the device, bounded.

```yaml
level: INFO
sink: file
path: /var/lib/gateway/logs/gateway.jsonl
max_bytes: 5000000      # 5 MB per file ...
backups: 4              # ... 25 MB of logs at most
capture_level: DEBUG
incident_dir: /var/lib/gateway/incidents   # the black box: 200 documents at most
```

**What you get.** A flight recorder in the literal sense. Memory is bounded (about
10 MB at the default 10,000 records; lower it with `max_records`), disk is bounded, there is
no dependency to install and no network to reach. An incident is written the moment a
fault is logged, so it survives the crash that follows. When the device is next
reachable — or when someone copies the directory to a USB stick — the incidents are
ready; the rotated log can be re-examined on a laptop with
`python -m obslog incidents gateway.jsonl`.

For a "send diagnostics" button, `recorder.snapshot()` returns what is retained right
now as one redacted document.

## Batch jobs and data pipelines

**The situation.** A nightly job processes ten thousand items and three fail. The log
is one long stream; finding the records for each failure is the work.

**The setup.** Make each item an execution, and the run a file.

```python
obslog.configure_from_mapping({"sink": "file", "path": f"runs/{run_id}.jsonl", "level": "DEBUG"})

for item in items:
    with log.operation("process_item", item_id=item.id):
        process(item)
obslog.shutdown()
```

```bash
python -m obslog summary runs/2026-11-14.jsonl            # what failed, and how often
python -m obslog incidents runs/2026-11-14.jsonl -o out/  # one document per failed item
```

**What you get.** One incident per failed item, attachable to a ticket, with the item's
own records and nothing from the nine thousand that succeeded. Because a run writes to
its own file, you can afford `DEBUG` and decide afterwards what to look at.

## CI and test suites

**The situation.** A test fails in CI and not on your machine. You get an assertion
message and a wall of interleaved output.

**The setup.** Retain everything during the run; keep evidence only for failures.

```python
# conftest.py
import pytest

import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory

recorder = FlightRecorder()
obslog.configure(level="DEBUG", sinks=[recorder])
evidence = IncidentDirectory("test-evidence")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    if report.when == "call" and report.failed:
        snapshot = recorder.snapshot(reason=item.nodeid)
        if snapshot is not None:
            evidence(snapshot)
```

**What you get.** A directory of evidence, one file per failed test, to upload as a
build artifact. For assertions on what your code logs, `obslog.testing.capture()` and
the snapshot helpers are the direct tools.

## AI-assisted triage

**The situation.** You want an agent to propose a root cause. Handing it the log is
slow, expensive and unreliable: most of what it reads is about other requests, and the
decisive `DEBUG` record may not be there at all.

**The setup.** Hand it incidents.

```python
def to_agent(incident):
    if incident.final:  # wait for the complete evidence
        queue.put(incident.to_json())


recorder = FlightRecorder(Stream(), on_incident=[IncidentDirectory("incidents"), to_agent])
```

or, from logs you already have:

```bash
kubectl logs deploy/checkout | python -m obslog incidents --json | my-agent
```

**What you get.** In the [evidence benchmark](evidence.md), the record that reveals the
cause was in every incident and in no `INFO` log, at about a fiftieth of the size of
the `DEBUG` log. The document also tells the agent where to look — the trigger, the
failing path, which scopes were still running — which `error_code`s to route by, and
whether the evidence is incomplete. Register your codes with `CodeRegistry` and attach
`hint`s to give it what you already know. obslog itself never calls a model.

## Regulated and restricted environments

**The situation.** Logs may hold credentials and personal data, nothing may leave the
network, and whatever you do has to be explainable.

**The setup.** Redaction runs before anything is retained, written or exported.

```python
obslog.configure(
    processors=[
        Redact(
            ["password", "token", "authorization", "ssn", "card"],
            patterns=[*SECRET_PATTERNS, r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"],  # e-mail addresses
        )
    ],
    sinks=[FlightRecorder(File("/var/log/app/app.jsonl"), on_incident=IncidentDirectory("inc"))],
)
```

**What you get.** No dependencies to audit beyond the standard library, no network I/O
unless you configure an exporter, deterministic output, a published schema that
`obslog validate` checks, and redaction that also covers exception messages and
tracebacks. See the [Redaction guide](../guides/redaction.md) for what it can and
cannot recognize — it is a safety net, not a guarantee, and obslog is not a compliance
product: records are not signed or tamper-evident.

## Multi-step workflows

**The situation.** Work that fans out and nests — an orchestrator, a rules engine, a
pipeline of tools — fails in step seven because of something step two decided.

**The setup.** One `operation()` per step; obslog links them.

```python
with log.operation("run_workflow", workflow=name):
    for step in steps:
        with log.operation(step.name) as op:
            op.set(inputs=summarize(step.inputs))
            result = step.run()
            op.set(outcome=result.status)
```

**What you get.** An incident whose outline is the workflow: every step with its
status and duration, the failing path marked, and the steps still running when it
failed shown as `open`. obslog stays domain-agnostic — it knows about scopes, not about
workflows; the step names and fields are yours.

## Latency investigations

**The situation.** Nothing fails, but one request in a thousand takes four seconds.

**The setup.** Trigger on duration instead of severity.

```python
def failed_or_slow(record):
    return record.severity_number >= obslog.Level.ERROR or (record.duration_ns or 0) > 2e9


recorder = FlightRecorder(Stream(), trigger=failed_or_slow, on_incident=IncidentDirectory("slow"))
```

**What you get.** The complete trail of each slow request, with per-step durations in
the outline, and nothing for the 999 fast ones.

## Where it does not fit

See [When obslog is the wrong choice](comparison.md#when-obslog-is-the-wrong-choice).
