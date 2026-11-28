"""Incidents across units of work and services (PRODUCT.md DIAG-021)."""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

import obslog
from obslog.diagnostics import FlightRecorder, Incident, watch_incidents
from obslog.integrations import ASGICorrelationMiddleware, downstream_incident
from obslog.testing import MemorySink, SequentialIds


def _provider(deliveries: list[Incident]) -> obslog.Telemetry:
    recorder = FlightRecorder(
        on_incident=deliveries.append, id_generator=SequentialIds(prefix="inc-"), linger=0
    )
    return obslog.configure(level="DEBUG", sinks=[recorder])


def test_a_watcher_collects_the_incidents_raised_inside_it() -> None:
    deliveries: list[Incident] = []
    log = _provider(deliveries).get_logger("job")

    with watch_incidents() as outer:
        with obslog.context(execution_id="a"):
            log.error("first")
        with watch_incidents() as inner, obslog.context(execution_id="b"):
            log.error("second")
        log.info("not.an.incident")
    with obslog.context(execution_id="c"):
        log.error("outside")

    assert outer == ["inc-1", "inc-2"]
    assert inner == ["inc-2"]  # nested watchers each see what was raised inside them


def test_a_watcher_sees_incidents_raised_by_tasks_and_propagated_threads() -> None:
    deliveries: list[Incident] = []
    log = _provider(deliveries).get_logger("job")

    async def failing_task() -> None:
        with obslog.context(execution_id="task"):
            log.error("in.a.task")

    def failing_thread() -> None:
        with obslog.context(execution_id="thread"):
            log.error("in.a.thread")

    with watch_incidents() as raised:
        asyncio.run(failing_task())
        worker = threading.Thread(target=obslog.propagate(failing_thread))
        worker.start()
        worker.join()
    assert raised == ["inc-1", "inc-2"]


async def _serve(app: Any, headers: list[tuple[bytes, bytes]] | None = None) -> list[dict]:
    sent: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request"}

    async def send(message: dict) -> None:
        sent.append(message)

    await app(
        {"type": "http", "method": "GET", "path": "/", "headers": headers or []}, receive, send
    )
    return sent


def _app(log: obslog.Logger, *, fail: bool) -> Any:
    async def app(scope: dict, receive: Any, send: Any) -> None:
        log.debug("work.started")
        if fail:
            log.error("work.failed", error_code="E_WORK")
        await send({"type": "http.response.start", "status": 500 if fail else 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    return app


@pytest.mark.parametrize("access_log", [False, True])
def test_the_middleware_names_the_requests_incident_in_a_header(access_log: bool) -> None:
    deliveries: list[Incident] = []
    log = _provider(deliveries).get_logger("svc")
    app = ASGICorrelationMiddleware(
        _app(log, fail=True), incident_header="X-Obslog-Incident", access_log=access_log
    )
    sent = asyncio.run(_serve(app))
    assert sent[0]["headers"] == [(b"x-obslog-incident", b"inc-1")]

    healthy = ASGICorrelationMiddleware(_app(log, fail=False), incident_header="x-obslog-incident")
    assert asyncio.run(_serve(healthy))[0]["headers"] == []


def test_the_header_is_off_by_default() -> None:
    deliveries: list[Incident] = []
    log = _provider(deliveries).get_logger("svc")
    sent = asyncio.run(_serve(ASGICorrelationMiddleware(_app(log, fail=True))))
    assert sent[0]["headers"] == []
    assert len(deliveries) == 1  # the incident is still raised, just not announced


def test_a_caller_links_the_downstream_incident_to_its_own() -> None:
    deliveries: list[Incident] = []
    log = _provider(deliveries).get_logger("caller")
    with obslog.context(execution_id="caller-request"):
        log.debug("calling.inventory", sku="A-1")
        found = downstream_incident(
            {"Content-Type": "application/json", "X-Obslog-Incident": "inc-remote-7"},
            service="inventory",
        )
    assert found == "inc-remote-7"
    [incident] = deliveries  # the caller's own trail, triggered by the link
    assert [record.event for record in incident.records] == [
        "calling.inventory",
        "downstream.incident",
    ]
    assert incident.records[-1].metadata == {
        "downstream_incident": "inc-remote-7",
        "service": "inventory",
    }


def test_downstream_incident_reads_raw_header_pairs_and_ignores_their_absence() -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("caller")
    pairs = [(b"x-obslog-incident", b"inc-9\r\n\x00")]
    assert downstream_incident(pairs, logger=log, level="WARNING") == "inc-9"
    assert sink.records[0].level == "WARNING"
    assert downstream_incident([(b"server", b"x")], logger=log) is None
    assert downstream_incident({"x-obslog-incident": "   "}, logger=log) is None
    assert len(sink.records) == 1
