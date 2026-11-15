"""Flight recorder: full detail for the executions that fail, and only for those.

Run from the repo root::

    python -m pip install -e .
    python examples/flight_recorder.py

Two orders are processed. Both log DEBUG detail; only the one that fails has that detail
shipped to the stream, and an incident document is written for it under ``incidents/``.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import obslog
from obslog.diagnostics import FlightRecorder, IncidentDirectory
from obslog.processors import Redact
from obslog.sinks import Stream

log = obslog.get_logger("shop")


def charge(card: str, amount: int) -> None:
    with log.operation("charge", phase="authorize") as op:
        op.set(amount=amount)
        log.debug("gateway.request", card=card, endpoint="/v1/charges")
        if amount > 1000:
            raise TimeoutError("gateway did not answer within 2s")
        log.debug("gateway.response", status=200)


def handle_order(order_id: int, amount: int) -> None:
    with obslog.context(execution_id=obslog.new_id(), request_id=f"req-{order_id}"):
        log.info("order.received", order_id=order_id)
        log.debug("cart.loaded", items=3, total=amount)
        try:
            with log.operation("checkout"):
                charge("4111-1111-1111-1111", amount)
        except TimeoutError as exc:
            log.error("order.failed", error=exc, error_code="GATEWAY_TIMEOUT", order_id=order_id)
            return
        log.info("order.completed", order_id=order_id)


def main() -> None:
    incidents = IncidentDirectory(Path(tempfile.mkdtemp()) / "incidents", indent=2)
    recorder = FlightRecorder(
        Stream(stream=sys.stdout, format=obslog.formats.console()),
        live_level="INFO",  # what is shipped as it happens
        on_incident=incidents,  # one evidence document per failure
    )
    # The provider level is the *capture* level: DEBUG records are built and retained,
    # but only shipped when their execution fails. Redaction runs in front of the
    # recorder, so nothing retained, released or written ever holds the card number.
    obslog.configure(level="DEBUG", sinks=[recorder], processors=[Redact(["card"])])

    print("--- order 1 succeeds: only INFO reaches the stream")
    handle_order(1, amount=40)

    print("--- order 2 fails: its DEBUG trail is released ahead of the error")
    handle_order(2, amount=5000)

    # The incident was written the moment it triggered (final: false), so it would have
    # survived a crash. It is rewritten in its final form once the execution tree has
    # settled - after `linger` seconds in a running service, or on flush as here.
    [path] = incidents.path.glob("*.json")
    print("--- incident as first written:", _summary(path))
    recorder.flush()
    print("--- incident once settled:    ", _summary(path))
    print(f"--- {path}")
    print("recorder:", recorder.stats())


def _summary(path: Path) -> str:
    document = json.loads(path.read_text(encoding="utf-8"))
    events = [record["event"] for record in document["records"]]
    return f"final={document['final']} error_codes={document['error_codes']} events={events}"


if __name__ == "__main__":
    main()
