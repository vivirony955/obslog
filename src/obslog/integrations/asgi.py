"""ASGI correlation middleware (PRODUCT.md §14, EXT-005, EXT-009, CTX-001).

A dependency-free ASGI middleware that establishes ambient correlation context per
HTTP request: a request id, the trace id of an inbound W3C ``traceparent`` header, and a
fresh execution — so every record emitted during the request is correlated.

With ``access_log=True`` the request itself becomes an ``http.request`` operation: one
record per request with its method, path, status and duration, and a root scope with an
explicit end — which is what lets a flight-recorder incident settle the moment the
request finishes instead of waiting out its ``linger`` window.

With ``incident_header="x-obslog-incident"`` a response whose request raised a flight
recorder incident names it in that header, so the caller can link its own evidence to
it (:func:`downstream_incident`; DIAG-021). Off by default: an incident id is opaque,
but it is still something you choose to tell a client.

Because it targets the ASGI protocol directly, it works with FastAPI, Starlette, and
any other ASGI framework without importing them.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from typing import TYPE_CHECKING, Any, Callable, Union

from obslog.core.context import context
from obslog.core.provider import get_logger, new_id
from obslog.diagnostics.watch import watch_incidents

if TYPE_CHECKING:
    from obslog.api.logger import Logger

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

# W3C Trace Context: version "-" trace-id "-" parent-id "-" flags.
_TRACEPARENT = re.compile(r"^[0-9a-f]{2}-([0-9a-f]{32})-[0-9a-f]{16}-[0-9a-f]{2}$")
#: Inbound ids are untrusted and end up on every record: keep them short and plain.
_MAX_ID_LENGTH = 128
_UNSAFE = re.compile(r"[^\x21-\x7e]")


def _header(headers: list[tuple[bytes, bytes]], name: str) -> str | None:
    wanted = name.lower().encode("latin-1")
    for key, value in headers:
        if key.lower() == wanted:
            return value.decode("latin-1")
    return None


def _clean(value: str | None) -> str | None:
    """Return an inbound id made safe to log, or ``None`` if nothing usable is left."""
    if value is None:
        return None
    cleaned = _UNSAFE.sub("", value)[:_MAX_ID_LENGTH]
    return cleaned or None


def _trace_id(headers: list[tuple[bytes, bytes]], fallback_header: str) -> str | None:
    traceparent = _header(headers, "traceparent")
    if traceparent is not None:
        match = _TRACEPARENT.match(traceparent.strip().lower())
        if match is not None and match.group(1).strip("0"):
            return match.group(1)
    return _clean(_header(headers, fallback_header))


class ASGICorrelationMiddleware:
    """Bind request/trace/execution correlation for the duration of each request.

    Args:
        app: The ASGI application to wrap.
        request_id_header: Header carrying the caller's request id; one is generated
            when it is absent or unusable.
        trace_id_header: Header consulted for a trace id when there is no valid W3C
            ``traceparent`` header.
        generate: Id factory; defaults to the default provider's.
        access_log: Scope each request as an ``http.request`` operation: its completion
            record carries ``method``, ``path``, ``status`` and the duration, and is an
            ``ERROR`` when the application raises.
        logger: Logger for the access log; defaults to ``get_logger("obslog.asgi")``.
        incident_header: Name a response header after which the id of the incident
            the request raised is sent, if it raised one before its response started;
            ``None`` (the default) sends nothing.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        request_id_header: str = "x-request-id",
        trace_id_header: str = "x-trace-id",
        generate: Callable[[], str] | None = None,
        access_log: bool = False,
        logger: Logger | None = None,
        incident_header: str | None = None,
    ) -> None:
        self._app = app
        self._request_id_header = request_id_header
        self._trace_id_header = trace_id_header
        self._generate = generate if generate is not None else new_id
        self._access_log = access_log
        self._logger = logger
        self._incident_header = (
            incident_header.lower().encode("latin-1") if incident_header else None
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = scope.get("headers") or []
        request_id = _clean(_header(headers, self._request_id_header)) or self._generate()
        fields: dict[str, object] = {"request_id": request_id}
        trace_id = _trace_id(headers, self._trace_id_header)
        if trace_id is not None:
            fields["trace_id"] = trace_id

        header = self._incident_header
        watching: AbstractContextManager[list[str]] = (
            watch_incidents() if header is not None else nullcontext([])
        )
        status: list[object] = []

        async def observe(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                status.append(message.get("status"))
                if header is not None and raised:
                    message = {
                        **message,
                        "headers": [
                            *(message.get("headers") or []),
                            (header, raised[0].encode("latin-1", "replace")),
                        ],
                    }
            await send(message)

        with watching as raised:
            if not self._access_log:
                with context(execution_id=self._generate(), **fields):
                    await self._app(scope, receive, observe)
                return

            log = self._logger if self._logger is not None else get_logger("obslog.asgi")
            # The operation is the root of the request's execution tree: its completion
            # record marks the end of the unit of work.
            request = log.operation(
                "http.request", method=scope.get("method"), path=scope.get("path")
            )
            with context(**fields), request as op:
                try:
                    await self._app(scope, receive, observe)
                finally:
                    if status:
                        op.set(status=status[0])


_Headers = Union[Mapping[str, str], Iterable[tuple[Union[str, bytes], Union[str, bytes]]]]


def downstream_incident(
    headers: _Headers,
    *,
    header: str = "x-obslog-incident",
    logger: Logger | None = None,
    level: str = "ERROR",
    **fields: object,
) -> str | None:
    """Link a downstream service's incident to this unit of work (DIAG-021).

    Call it with the headers of a response from a service that runs
    ``ASGICorrelationMiddleware(incident_header=...)``. When they name an incident,
    a ``downstream.incident`` record is logged carrying its id as
    ``downstream_incident`` — at ``ERROR`` by default, so that this service's flight
    recorder captures its own side of the failure too, joined to the other side by
    that id. Returns the id, or ``None`` when there is none. ``fields`` are added to
    the record (the downstream service's name, say). Works with any HTTP client: pass
    a mapping or ``(name, value)`` pairs.
    """
    wanted = header.lower()
    found: str | None = None
    pairs = headers.items() if isinstance(headers, Mapping) else headers
    for name, value in pairs:
        text = name.decode("latin-1") if isinstance(name, bytes) else str(name)
        if text.lower() == wanted:
            found = value.decode("latin-1") if isinstance(value, bytes) else str(value)
            break
    found = _clean(found)
    if found is None:
        return None
    log = logger if logger is not None else get_logger("obslog.downstream")
    log.log(level, "downstream.incident", downstream_incident=found, **fields)
    return found
