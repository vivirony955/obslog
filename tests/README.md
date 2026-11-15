# Tests

Test layout (PRODUCT.md §17, `FR-023`):

| Path | Purpose |
|---|---|
| `unit/` | Fast tests of individual components and of the pipeline end to end (logger → sink → formatter → reader). |
| `unit/test_properties.py` | Hypothesis property tests: serialization is strict and deterministic, the formatter and reader round-trip, redaction never leaks, flight-recorder invariants. |
| `unit/test_schema_conformance.py` | Validates emitted records, bundles and incidents against the published schemas in `schemas/`. |
| `unit/test_evidence_benchmark.py` | Asserts the result of `evals/evidence.py`: every incident holds the record that reveals its cause, and stays small. |
| `benchmarks/` | Hot-path benchmarks: enabled/disabled emit, `bind`, context, flight recorder (`NFR-PERF-005`, `NFR-PERF-007`). Deselected by default; run with `pytest tests/benchmarks -m benchmark`. |

Tests use the injectable deterministic `Clock` and `IdGenerator` (`NFR-MAINT-003`)
and the public helpers in `obslog.testing`.

The property and conformance tests need `hypothesis` and `jsonschema` (both in the `dev`
extra) and skip without them — a run that reports those files as skipped has not checked
those guarantees.
