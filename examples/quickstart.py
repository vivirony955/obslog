"""Quickstart for obslog (PRODUCT.md §10).

Run with the package importable, e.g. from the repo root::

    python -m pip install -e .
    python examples/quickstart.py
"""

from __future__ import annotations

import obslog


def charge_card(amount: int) -> None:
    log = obslog.get_logger(__name__).bind(component="payments")
    with log.operation("charge_card", phase="authorize") as op:
        op.set(amount=amount)
        if amount <= 0:
            raise ValueError("amount must be positive")
        log.info("gateway.ok", provider="acme-pay")


def main() -> None:
    # Zero-config: console on a TTY, deterministic JSON when piped.
    log = obslog.get_logger(__name__)

    log.info("service.started", version="0.1.0.dev0")

    # Ambient correlation flows across calls (and async boundaries).
    with obslog.context(execution_id=obslog.new_id(), request_id="req-42"):
        log.info("order.received", order_id=7, items=3)
        try:
            charge_card(0)
        except ValueError as exc:
            log.error("order.failed", error=exc, error_code="INVALID_AMOUNT", order_id=7)


if __name__ == "__main__":
    main()
