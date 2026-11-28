# Architecture Decision Records

ADRs capture significant, hard-to-reverse architectural decisions. Each ADR is
immutable once accepted; a later decision that changes it is recorded as a new ADR
that supersedes the old one. ADRs cite the requirement IDs in `PRODUCT.md` they
implement or change.

| ADR | Title | Status |
|---|---|---|
| [ADR-0001](ADR-0001-architecture.md) | Typed Facade + Sink back-end with a stable, versioned Record schema | Accepted |
| [ADR-0002](ADR-0002-root-execution.md) | Add `root_execution` to the Record (schema 1.1) | Accepted |
| [ADR-0003](ADR-0003-flight-recorder.md) | Tail-triggered flight recorder and the incident document | Accepted |
| [ADR-0004](ADR-0004-stored-evidence.md) | Stored evidence: reading records back, replaying them, and a command line | Accepted |
| [ADR-0005](ADR-0005-record-construction.md) | Build records by installing the instance dictionary | Accepted |
| [ADR-0006](ADR-0006-production-hardening.md) | Production hardening: bytes, delivery threads, forks and signals | Accepted |
| [ADR-0007](ADR-0007-evidence-beyond-the-process.md) | Evidence beyond the process: rings, baselines, seals, links and drills | Accepted |

## Writing a new ADR

Copy the structure of ADR-0001: **Context** (the problem and the options weighed),
**Decision** (what we chose), **Consequences** (positive, negative, follow-ups).
Reference affected `PRODUCT.md` requirement IDs. Number ADRs sequentially.
