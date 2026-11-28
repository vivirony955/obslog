# Evaluations

Checks that obslog's evidence is worth handing to an agent. They are not part of the
SDK and are not shipped in the package: nothing under `src/obslog` calls a model
(`PRIN-008`).

## The evidence benchmark

```bash
python evals/evidence.py          # a table
python evals/evidence.py --json   # the same, machine-readable
```

An agent — or an engineer — cannot find a cause that is not in what it is given, and
cannot read what does not fit in its context. `evidence.py` measures those two bounds
before any reasoning happens.

It injects eight faults into a simulated checkout service, one per run of 40 requests.
Each fault shows only as an unusual **value** in a `DEBUG` record emitted well before
anything fails; the exception itself is generic (`TimeoutError: timed out`). For each
run it compares three kinds of evidence:

| Evidence | What it is |
|---|---|
| INFO logs | every record at `INFO` and above — what a typical production service ships |
| DEBUG logs | every record, as if `DEBUG` were always on |
| incident | the obslog incident document for the failed execution |

and reports whether the record that reveals the cause is present, how large the
evidence is (tokens are estimated as bytes ÷ 4), and what share of its records are
about the failed execution.

Result (deterministic: a frozen clock and sequential ids):

| | INFO logs | DEBUG logs | incident |
|---|---:|---:|---:|
| Cause is in the evidence | 0 / 8 | 8 / 8 | 8 / 8 |
| Mean size (≈ tokens) | 27,771 | 66,620 | 1,461 |
| Records about the failure | 2% | 2% | 100% |

### What this does and does not show

- It shows that an incident carries the same decisive evidence as a full `DEBUG` log at
  about a fiftieth of the size, without `DEBUG` ever having been shipped.
- The faults are **chosen** to be invisible at `INFO`; that is the case the flight
  recorder exists for, not a claim about every failure. When the error message already
  names the cause, any of the three will do.
- It measures the evidence, not an agent. Presence of the cause is necessary for a
  correct diagnosis, not sufficient.
- The workload is synthetic. The sizes will differ on yours; the mechanism will not.

`tests/unit/test_evidence_benchmark.py` asserts the result, so a change that makes an
incident lose the cause, or stop being small, fails CI.

### Asking an agent

To measure diagnosis rather than evidence, pass a command that reads a prompt on
standard input and prints an answer:

```bash
python evals/evidence.py --agent "my-agent --model some-model"
```

Each scenario is then put to the command three times — once per kind of evidence — and
an extra row reports how often the answer named the cause. Scoring is deliberately
crude: an answer counts when it contains the scenario's keywords (see `SCENARIOS`).
Read the answers before trusting the count, and expect to adapt the prompt and the
scoring to your agent.
