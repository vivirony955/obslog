# Tests

Test layout (PRODUCT.md §17, `FR-023`):

| Directory | Purpose |
|---|---|
| `unit/` | Fast, isolated tests of individual components. |
| `integration/` | End-to-end pipeline tests (logger → sink → formatter). |
| `property/` | Hypothesis-based tests (formatter/processor round-trips; redaction-never-leaks). |
| `benchmarks/` | Hot-path benchmarks for enabled/disabled emit (`NFR-PERF-005`). |

Tests use the injectable deterministic `Clock` and `IdGenerator` (`NFR-MAINT-003`)
and the public helpers in `obslog.testing`. Suites are added as each milestone lands.
