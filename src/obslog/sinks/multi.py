"""Fan-out sink (PRODUCT.md §7, NFR-MAINT-004).

Dispatches each record to several sinks. The provider already fans out across its
configured sinks; ``Multi`` is for composing several sinks into one where a single
``Sink`` is expected — which is also what the provider does when processors are
configured. One sink failing therefore must not starve the others.
"""

from __future__ import annotations

import contextlib

from obslog.api.protocols import Sink
from obslog.core.record import Record


class Multi:
    """A sink that forwards each record to every wrapped sink in order.

    Every sink receives the record even if an earlier one fails; the first failure is
    then raised, so the provider's failure policy still sees it.
    """

    def __init__(self, *sinks: Sink) -> None:
        self._sinks = tuple(sinks)

    def emit(self, record: Record) -> None:
        failure: Exception | None = None
        for sink in self._sinks:
            try:
                sink.emit(record)
            except Exception as exc:
                if failure is None:
                    failure = exc
        if failure is not None:
            raise failure

    def flush(self) -> None:
        """Flush every wrapped sink that can be flushed."""
        self._each("flush")

    def close(self) -> None:
        """Close every wrapped sink through whichever of ``close``/``shutdown`` it offers."""
        self._each("close", "shutdown")

    def _each(self, *names: str) -> None:
        for sink in self._sinks:
            for name in names:
                method = getattr(sink, name, None)
                if callable(method):
                    with contextlib.suppress(Exception):
                        method()
                    break
