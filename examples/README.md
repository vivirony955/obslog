# Examples

Runnable, copy-pasteable usage examples. Each maps to a section of `PRODUCT.md` and a
guide under `docs/`. Run them from the repository root after `python -m pip install -e .`.

| Example | Shows |
|---|---|
| `quickstart.py` | Events, bound and ambient context, operations, structured errors (PRODUCT.md §10). |
| `flight_recorder.py` | Detail shipped only for the execution that fails, and the incident document written for it — first as it triggers, then once it has settled (PRODUCT.md §13.1; [guide](../docs/guides/flight-recorder.md)). |

For the command line, write a log and read it back:

```bash
python examples/quickstart.py 2> app.jsonl
python -m obslog summary app.jsonl
```

The evidence benchmark is in [`evals/`](../evals/).
