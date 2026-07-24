<!-- Thanks for contributing to obslog! -->

## Summary

<!-- What does this change and why? -->

## Requirement IDs

<!-- Which PRODUCT.md requirement(s) does this implement or modify? e.g. FR-001, NFR-PERF-002 -->

## Checklist

- [ ] Traces to a `PRODUCT.md` requirement (amended the spec first if none existed)
- [ ] Keeps the SDK domain-agnostic (`PRIN-002`) and does not call an LLM (`PRIN-008`)
- [ ] `ruff check .` and `ruff format --check .` pass
- [ ] `mypy` passes (strict)
- [ ] `pytest --cov` passes; new behavior is covered
- [ ] `CHANGELOG.md` updated under **Unreleased**
- [ ] Any frozen API / schema change includes an ADR
