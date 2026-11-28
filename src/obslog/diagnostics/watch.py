"""Which incidents a unit of work raised (PRODUCT.md DIAG-021).

A unit of work that failed often has to say so to someone else — the caller of a
request, the queue a job came from, a supervisor — and the most useful thing it can
hand over is a reference to its evidence. :func:`watch_incidents` collects the id of
every incident raised by records emitted inside the block, on this task or any task or
thread that inherited its context::

    with watch_incidents() as raised:
        handle(job)
    if raised:
        job.fail(evidence=raised[0])

It is how the ASGI middleware can name a request's incident in a response header
(``incident_header=``), so the caller can link the incident on its side to it
(``obslog.integrations.downstream_incident``). Nothing here knows about HTTP or jobs
(PRIN-002): it is a list in the ambient context that the flight recorder appends to.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_WATCHERS: ContextVar[tuple[list[str], ...]] = ContextVar("obslog_incident_watchers", default=())


@contextmanager
def watch_incidents() -> Iterator[list[str]]:
    """Collect the ids of incidents raised inside the block, first raised first."""
    raised: list[str] = []
    token = _WATCHERS.set((*_WATCHERS.get(), raised))
    try:
        yield raised
    finally:
        _WATCHERS.reset(token)


def notify(incident_id: str) -> None:
    """Tell every enclosing watcher about ``incident_id`` (called by the recorder)."""
    for raised in _WATCHERS.get():
        if incident_id not in raised:
            raised.append(incident_id)
