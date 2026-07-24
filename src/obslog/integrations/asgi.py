"""ASGI correlation middleware (PRODUCT.md §14, EXT-005, CTX-001).

A dependency-free ASGI middleware that establishes ambient correlation context per
HTTP request: it reads a request-id and trace-id from inbound headers (generating a
request id if absent) and a fresh ``execution_id``, then runs the downstream app inside
an ``obslog.context`` so every log emitted during the request is correlated.

Because it targets the ASGI protocol directly, it works with FastAPI, Starlette, and
any other ASGI framework without importing them (the SDK stays domain-agnostic).
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Callable

from obslog.core.context import context
from obslog.core.provider import new_id

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]


def _header(headers: list[tuple[bytes, bytes]], name: str) -> str | None:
    wanted = name.lower().encode("latin-1")
    for key, value in headers:
        if key.lower() == wanted:
            return value.decode("latin-1")
    return None


class ASGICorrelationMiddleware:
    """Bind request/trace/execution correlation for the duration of each request."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        request_id_header: str = "x-request-id",
        trace_id_header: str = "x-trace-id",
        generate: Callable[[], str] | None = None,
    ) -> None:
        self._app = app
        self._request_id_header = request_id_header
        self._trace_id_header = trace_id_header
        self._generate = generate if generate is not None else new_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = scope.get("headers") or []
        request_id = _header(headers, self._request_id_header) or self._generate()
        fields: dict[str, object] = {"execution_id": self._generate(), "request_id": request_id}
        trace_id = _header(headers, self._trace_id_header)
        if trace_id is not None:
            fields["trace_id"] = trace_id

        with context(**fields):
            await self._app(scope, receive, send)
