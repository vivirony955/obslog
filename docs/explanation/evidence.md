# Does it help? The evidence benchmark

obslog's claim is that an incident gives an agent — or an engineer — what it needs to
find a root cause. Part of that claim can be measured without a model, and is.

A reader cannot find a cause that is not in what it is given, and cannot use what does
not fit in its context. Those two things bound any diagnosis before reasoning starts.
The benchmark in `evals/evidence.py` measures them (`DIAG-015`).

## The setup

Eight faults are injected into a simulated checkout service, one per run of 40
requests: an expired token, a feature flag switched on too early, a stale shard map, an
exhausted connection pool, an unsupported currency, an empty reply from another
service, a stale cache entry, retries without backoff.

Each fault shows only as an unusual **value** in a `DEBUG` record, emitted well before
anything fails. The exception that finally surfaces is generic — `TimeoutError: timed
out`, `ValueError: cannot price order`. This is the common hard case: the error says
what broke, an earlier record says why.

For each run, three kinds of evidence are compared:

| Evidence | What it is |
|---|---|
| INFO logs | every record at `INFO` and above — what a typical production service ships |
| DEBUG logs | every record, as if `DEBUG` were always on |
| incident | the obslog incident document for the failed execution |

## The result

| | INFO logs | DEBUG logs | incident |
|---|---:|---:|---:|
| The record that reveals the cause is present | 0 / 8 | 8 / 8 | 8 / 8 |
| Mean size (≈ tokens) | 27,771 | 66,620 | 1,461 |
| Share of records that are about the failure | 2% | 2% | 100% |

The incident holds the decisive record in every case, at about a fiftieth of the size
of the `DEBUG` log — and the service never shipped `DEBUG`. Its `baseline` section goes
further and names the field that reveals the cause, in 8 of 8 cases, among 1.2 flagged
fields on average: the value that differs from every request that succeeded. The `INFO` log, which is
what most teams have when something fails, does not contain the cause at all.

The run is deterministic (a frozen clock and sequential ids), and
`tests/unit/test_evidence_benchmark.py` asserts the result: a change that makes an
incident lose the cause, or stop being small, fails CI.

```bash
python evals/evidence.py          # reproduce the table
python evals/evidence.py --json   # per-scenario numbers
```

## What it does not show

- **The faults are chosen to be invisible at `INFO`.** That is the case the flight
  recorder exists for, not a claim about every failure. When the error message already
  names the cause, all three kinds of evidence will do.
- **It measures evidence, not diagnosis.** That the cause is present is necessary for a
  correct answer, not sufficient. How well a particular agent uses an incident is a
  separate question — one you can put to your own agent with
  `python evals/evidence.py --agent "your-command"`; see `evals/README.md`.
- **Token counts are estimates** (bytes ÷ 4), and the workload is synthetic. Sizes will
  differ on yours. The mechanism — the failed execution's records, and only those —
  will not.
- **A stored `DEBUG` log filtered to one execution** is about as small as the incident.
  The difference is that you must have shipped `DEBUG` for everything, and known which
  execution to ask for.

obslog never calls a model, in the benchmark or anywhere else (`PRIN-008`).
