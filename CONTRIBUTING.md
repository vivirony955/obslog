# Contributing to obslog

Thank you for helping build obslog. This project is governed by a single source of
truth: [`PRODUCT.md`](PRODUCT.md). Please read it before contributing.

## Ground rules

1. **Trace your work to a requirement.** Every change should reference the
   `PRODUCT.md` requirement ID(s) it implements or modifies (e.g. `FR-001`,
   `NFR-PERF-002`). If no requirement covers your need, **amend `PRODUCT.md` first**
   (see its §0.3 amendment process), then implement.
2. **Respect the constitution.** `PRIN-002` (strictly domain-agnostic) and `PRIN-008`
   (never call an LLM) are non-negotiable. PRs that introduce domain/business
   semantics or model calls into the core will be rejected.
3. **Contracts are expensive.** Changes to any frozen public API (`API-*`) or the
   Record schema (`SCHEMA-*`) require an ADR in `docs/adr/` and must follow the
   versioning policy (`PRODUCT.md` §16).

## Development setup

```bash
python -m pip install -e ".[dev]"
```

## Quality gates (must pass locally and in CI — `REL-012`)

```bash
ruff check .
ruff format --check .      # also formats Python code blocks in Markdown
mypy
pytest --cov
mkdocs build --strict      # needs the `docs` extra
```

- Public API must pass **strict** type checking (`NFR-MAINT-002`) and be fully typed
  and documented (`API-018`, `DOC-006`).
- New behavior needs tests; prefer property-based tests for processors/formatters
  (`FR-023`). Maintain coverage above the configured threshold (`NFR-MAINT-005`).
- The evidence benchmark (`python evals/evidence.py`) is asserted by a unit test
  (`DIAG-015`): a change must not make an incident lose the record that reveals its
  cause, or grow.
- If the public surface changes, update `docs/reference/stability.md` and the list in
  `AGENTS.md`.

[`AGENTS.md`](AGENTS.md) has the repository map, the conventions and the gotchas.

## Commit & PR conventions

- Keep PRs focused and small. Describe the user-visible effect and link requirement
  IDs and any ADR.
- Add a `CHANGELOG.md` entry under **Unreleased**.
