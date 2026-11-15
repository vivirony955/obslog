"""Ambient correlation context (PRODUCT.md §11, CTX-001..007).

Correlation fields (``execution_id``, ``trace_id``, ``request_id``, …) are stored in
a ``ContextVar`` so they propagate across function calls and ``async``/``await``
boundaries without manual threading. ``context()`` sets fields on entry and restores
the previous state on exit, exception-safe (CTX-002).

A new thread starts with an empty context — that is how ``contextvars`` works, and it
is what keeps unrelated work apart (CTX-005). To carry correlation into a worker
thread on purpose, hand it the callable through :func:`propagate` (CTX-007).
"""

from __future__ import annotations

import functools
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from types import MappingProxyType
from typing import Callable, TypeVar

_T = TypeVar("_T")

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


def propagate(function: Callable[..., _T]) -> Callable[..., _T]:
    """Return ``function`` bound to the ambient context of the caller (CTX-007).

    Work handed to another thread starts with an empty context, so its records lose
    their ``execution_id`` and fall out of the execution tree. Wrap the callable where
    the work is submitted and the worker runs with the submitter's correlation::

        with obslog.context(execution_id=obslog.new_id()):
            future = executor.submit(obslog.propagate(resize), image)

    Each wrapped callable gets its own copy of the context: what the worker binds stays
    in the worker. ``asyncio`` tasks and ``asyncio.to_thread`` already copy the context
    and need none of this.
    """
    captured = copy_context()

    @functools.wraps(function)
    def run(*args: object, **kwargs: object) -> _T:
        # A Context can be entered once at a time; copy so the result stays reusable.
        return captured.copy().run(function, *args, **kwargs)

    return run
