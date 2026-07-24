"""Lazy field evaluation (PRODUCT.md API-007, PRIN-005).

A ``Lazy`` wraps a zero-argument callable that is invoked only if the enclosing log
call is actually emitted (i.e. the level is enabled). This keeps disabled telemetry
close to free.
"""

from __future__ import annotations

from typing import Callable


class Lazy:
    """Defer computation of a field value until (and unless) a record is emitted."""

    __slots__ = ("_fn",)

    def __init__(self, fn: Callable[[], object]) -> None:
        self._fn = fn

    def evaluate(self) -> object:
        """Invoke the wrapped callable and return its value."""
        return self._fn()


def lazy(fn: Callable[[], object]) -> Lazy:
    """Wrap ``fn`` so it is evaluated only when the log call is emitted (API-007)."""
    return Lazy(fn)
