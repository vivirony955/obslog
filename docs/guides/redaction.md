# Redaction Guide

An incident is meant to leave the process — to a file, a ticket, an agent. Before it
does, secrets have to come out of it. `Redact` is the processor that does that
(PRODUCT.md `NFR-SEC-001`, `NFR-SEC-002`, `NFR-SEC-007`).

Redaction is a safety net. It removes what it can recognize. The first defence is not
to log a secret in the first place.

## What it masks

```python
from obslog.processors import SECRET_PATTERNS, Redact

obslog.configure(
    processors=[Redact(["password", "token", "authorization"], patterns=SECRET_PATTERNS)],
    sinks=[...],
)
```

**By key.** A value stored under a listed key is masked, at any depth, in `metadata`
and `hint`:

```python
log.info("login", password="hunter2", auth={"token": "abc"})
# metadata: {"password": "***", "auth": {"token": "***"}}
```

**Inside text.** The same keys are masked where they appear *in a string* as
`key=value` or `"key": "value"`. This is how secrets usually escape — nobody logs
`password=…` on purpose, but an exception message, a traceback, a URL or a dumped
payload carries one:

```python
raise ValueError("auth failed for token=sk-live-abc123")
# error.message: "auth failed for token=***"   (and the same in error.stack)
```

| In the text | After |
|---|---|
| `token=abc123` | `token=***` |
| `{"password": "hunter2"}` | `{"password": "***"}` |
| `https://api/x?token=abc&n=1` | `https://api/x?token=***&n=1` |
| `Authorization: Bearer abc.def` | `Authorization: ***` |

It applies to `message`, `error.message`, `error.stack`, `tags`, and every string value
in `metadata` and `hint`.

**By pattern.** Anything matching a regular expression you supply is masked in that
same text. `SECRET_PATTERNS` is a ready-made set for credential shapes that can be
recognized without knowing your application:

| Shape | Example |
|---|---|
| HTTP `Authorization` value | `Bearer eyJhbGciOi…`, `Basic dXNlcjpwYXNz` |
| JSON Web Token | `eyJhbGciOiJIUzI1NiJ9.eyJzdWIi….c2lnbmF0…` |
| PEM private key | `-----BEGIN RSA PRIVATE KEY----- … -----END RSA PRIVATE KEY-----` |
| Credentials in a URL | `postgres://admin:s3cret@db/app` → `postgres://***@db/app` |

Add your own for what is specific to you — personal data, your key formats:

```python
EMAIL = r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"
CARD = r"\b\d(?:[ -]?\d){12,18}\b"

Redact(["password"], patterns=[*SECRET_PATTERNS, EMAIL, CARD])
```

From a config file or the environment: `redact: [password, token]` and
`redact_secrets: true` (`OBSLOG_REDACT`, `OBSLOG_REDACT_SECRETS`).

## Where it runs

Processors run before any sink. So redaction happens before a record is formatted,
exported, **retained by the flight recorder**, or written into an incident. There is no
unredacted copy downstream of it.

```
Logger → [ Redact → … ] → FlightRecorder → Stream / File / exporter
                              └→ incident
```

Put `Redact` first in the processor list unless a processor before it needs the
original value.

## What it cannot do

Be clear with yourself about these:

- **Keys match exactly.** `token` does not match `access_token` or `tokens`. List the
  names you use. Matching is case-insensitive unless `case_sensitive=True`.
- **An unquoted value ends at whitespace.** In `password=two words`, only `two` is
  masked — nothing can tell where an unquoted value ends. Quoted values
  (`password="two words"`) are masked whole.
- **It cannot recognize what has no shape.** A secret under a key you did not list,
  that matches no pattern — an internal token format, a hash — passes through. Add the
  key or a pattern.
- **Objects are not searched.** A value that is not a string, mapping, list or tuple is
  serialized by its `repr()` *after* redaction. Log fields, not objects.
- **`event` and the correlation ids are not touched.** They are identifiers; keep
  secrets out of them.
- **It cannot undo what was already shipped.** Adding a key masks records from then on.

The property tests in `tests/unit/test_properties.py` state the guarantee precisely:
a value under a denylisted key, in any nesting, and a token embedded in text in any of
the forms above, never appears in the serialized record.

## Options

| Option | Default | Meaning |
|---|---|---|
| `keys` | none | Key names to mask, by key and inside text. |
| `patterns` | none | Regular expressions (strings or compiled) masked in text. |
| `mask` | `"***"` | The replacement. |
| `case_sensitive` | `False` | Match `keys` case-sensitively. |
| `scan_text` | `True` | Mask inside strings. `False` masks by key only. |

`Redact` returns the record it was given when nothing matched, so on records with
nothing to hide its cost is the scan alone.
