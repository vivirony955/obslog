# Testing your evidence: drills

The last step of the production checklist is "trigger a failure in staging and read the
incident". A drill does that in a test, for every `operation()` scope of a unit of work,
and tells you where the evidence falls short — before an incident does.

```python
from obslog.testing import drill


def test_checkout_failures_are_explainable():
    report = drill(lambda: checkout(cart), expect=["order_id", "error_code"])
    print(report)
    report.assert_complete()
```

```text
evidence coverage 67% over 3 scope(s)
  #1   checkout                         ok  (records=6)
  #2   reserve                          ok  (records=4)
  #3   charge                           missing error_code  (records=5)
```

## What it does

1. Runs `work` once, to learn which scopes it enters and in what order.
2. Runs it again once per scope, raising `DrillFault` as that scope is entered — inside
   the scope, so the scope records the failure as its own.
3. For each run, finds the incident that captured the fault and checks that some record
   in it carries each expected field: a `metadata` key, or a reserved field that is set
   (`error_code`, `request_id`, …).

`expect` is a list for every scope, or a mapping from scope name to a list, with `"*"`
for every scope:

```python
drill(handler, expect={"*": ["request_id"], "charge": ["error_code", "amount"]})
```

A field logged *inside* a scope is missing when that scope fails as it starts — the
drill reports what would really be there.

## What a result tells you

| Result | Usual fix |
|---|---|
| `NO INCIDENT` | The failure never reaches an `ERROR` record: the code swallows it without logging, or the recorder has no handler. |
| `missing <field>` | Log the field earlier — on the enclosing operation (`log.operation("charge", order_id=…)`), or bind it. |
| `raised` is `None` | The code handled the fault; that is fine if it also logged it. |

## Details

- `work` may return an awaitable; it is run to completion.
- `telemetry=` drills a provider of your own; otherwise the default provider is used.
  Either way it is redirected to the drill's own flight recorder while the drill runs,
  and restored afterwards.
- A drill patches `Logger.operation` while it runs. Run it where nothing else logs at
  the same time, as tests do.
- `work` must enter the same scopes in the same order every time; the drill fails a
  scope by its position.
