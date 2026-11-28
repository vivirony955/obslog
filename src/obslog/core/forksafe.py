"""Fork safety (PRODUCT.md NFR-MAINT-007).

``os.fork()`` copies one thread into the child. A lock another thread held at that
moment stays locked there for ever, because the thread that would release it does not
exist; a background thread does not exist either; and whatever the parent had buffered
is now buffered twice. Pre-fork servers (gunicorn, uWSGI, ``multiprocessing`` with the
``fork`` start method) fork with the SDK already configured, so every object in the SDK
that owns a lock, a thread, a buffer or a file registers here and is told to start over
in the child.

An object opts in with ``track(self)`` and a method ``_after_fork()``. One hook is
registered with the interpreter for the whole process, and tracked objects are held
weakly, so short-lived objects cost nothing once they are gone.
"""

from __future__ import annotations

import contextlib
import os
import weakref
from typing import Protocol


class _Forkable(Protocol):
    def _after_fork(self) -> None: ...


_tracked: weakref.WeakSet[_Forkable] = weakref.WeakSet()
_hooked = False


def track(obj: _Forkable) -> None:
    """Have ``obj._after_fork()`` called in every forked child; keeps no reference."""
    global _hooked
    if not _hooked:
        _hooked = True
        register = getattr(os, "register_at_fork", None)
        if register is not None:  # absent where there is no fork (Windows)
            register(after_in_child=reinitialize)
    _tracked.add(obj)


def reinitialize() -> None:
    """Run every tracked object's ``_after_fork`` (what the fork hook does in a child)."""
    for obj in list(_tracked):
        # One object failing to start over must not leave the others locked.
        with contextlib.suppress(Exception):
            obj._after_fork()
