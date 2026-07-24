"""Ambient correlation context (PRODUCT.md §11, CTX-001..005).

Correlation fields (``execution_id``, ``trace_id``, ``request_id``, …) are stored in
a ``ContextVar`` so they propagate across function calls, threads (per-context), and
``async``/``await`` boundaries without manual threading. ``context()`` sets fields on
entry and restores the previous state on exit, exception-safe (CTX-002).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType

# An immutable empty mapping as the default avoids sharing a mutable default (B039).
_EMPTY: Mapping[str, object] = MappingProxyType({})
_CTX: ContextVar[Mapping[str, object]] = ContextVar("obslog_context", default=_EMPTY)


def get_context() -> Mapping[str, object]:
    """Return the current ambient context mapping (read-only)."""
    return _CTX.get()


@contextmanager
def context(**fields: object) -> Iterator[None]:
    """Bind ambient correlation ``fields`` for the duration of the ``with`` block.

    Fields are merged over the current context; on exit the previous context is
    restored (CTX-002). Nested blocks compose; unrelated tasks never observe each
    other's context (CTX-005).
    """
    current = _CTX.get()
    merged: dict[str, object] = dict(current)
    merged.update(fields)
    token = _CTX.set(merged)
    try:
        yield
    finally:
        _CTX.reset(token)
