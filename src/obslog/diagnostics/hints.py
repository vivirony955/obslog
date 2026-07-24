"""Diagnostic hint helper (PRODUCT.md DIAG-005).

A ``hint`` is application-supplied structured guidance carried verbatim by the SDK;
the SDK never interprets it. This helper just builds a plain dict ergonomically — it
imposes no schema or semantics.
"""

from __future__ import annotations


def hint(
    *, category: str | None = None, retryable: bool | None = None, **extra: object
) -> dict[str, object]:
    """Build a diagnostic-hint mapping (carried verbatim on ``Record.hint``)."""
    result: dict[str, object] = {}
    if category is not None:
        result["category"] = category
    if retryable is not None:
        result["retryable"] = retryable
    result.update(extra)
    return result
