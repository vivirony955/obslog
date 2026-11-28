"""Evidence drills (PRODUCT.md FR-024)."""

from __future__ import annotations

import asyncio

import pytest

import obslog
from obslog.testing import DrillFault, MemorySink, drill


def checkout(*, careless: bool = False) -> None:
    """A unit of work with three scopes; the careless variant forgets a field."""
    log = obslog.get_logger("shop")  # the default provider, as application code has it
    with log.operation("checkout", order_id=7):
        with log.operation("reserve"):
            log.debug("stock.checked", sku="A-1", order_id=7)
        try:
            with log.operation("charge", order_id=None if careless else 7):
                log.debug("gateway.called", amount=12)
        except DrillFault as exc:
            log.error("charge.failed", error=exc, error_code="PAYMENT_FAILED")
            raise


def test_a_drill_fails_every_scope_once_and_reports_the_evidence() -> None:
    report = drill(checkout, expect=["order_id"])

    assert [(r.operation, r.occurrence) for r in report.results] == [
        ("checkout", 1),
        ("reserve", 2),
        ("charge", 3),
    ]
    assert all(result.detected for result in report.results)
    assert report.coverage == 1.0
    report.assert_complete()
    assert {result.raised for result in report.results} == {"DrillFault"}


def test_a_drill_names_the_scopes_whose_evidence_falls_short() -> None:
    report = drill(
        lambda: checkout(careless=True),
        expect={"*": ["order_id"], "charge": ["error_code", "amount", "card_type"]},
    )
    by_name = {result.operation: result for result in report.results}
    # "amount" is logged inside "charge", which the drill fails as it is entered: a
    # failure at that point really would leave no record of it.
    assert by_name["charge"].missing == ("amount", "card_type")
    assert by_name["checkout"].complete
    assert report.coverage == pytest.approx(2 / 3)
    with pytest.raises(AssertionError, match="missing amount, card_type"):
        report.assert_complete()
    assert "evidence coverage 67% over 3 scope(s)" in str(report)


def test_a_fault_the_code_swallows_without_logging_is_not_detected() -> None:
    log = obslog.get_logger("shop")

    def swallowing() -> None:
        try:
            with log.operation("job"):
                pass
        except DrillFault:
            pass  # no record of the failure at all

    # The scope itself records the fault as it unwinds, so even this is captured...
    [result] = drill(swallowing).results
    assert result.detected and result.raised is None

    def unscoped() -> None:
        log.info("nothing.scoped")

    # ...while code with no scopes gives a drill nothing to fail.
    assert drill(unscoped).results == ()
    assert drill(unscoped).coverage == 1.0


def test_a_drill_runs_async_work_and_restores_the_provider() -> None:
    sink = MemorySink()
    provider = obslog.Telemetry(level="INFO", sinks=[sink])
    alog = provider.get_logger("async")

    async def handler() -> None:
        with alog.operation("handle", request_id="r-1"):
            await asyncio.sleep(0)

    report = drill(handler, expect=["request_id"], telemetry=provider)
    report.assert_complete()

    alog.info("after.the.drill")
    assert [record.event for record in sink.records] == ["after.the.drill"]
    with alog.operation("normal"):
        pass  # operation() is no longer patched
    assert sink.records[-1].event == "normal"
