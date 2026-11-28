"""Provider lifecycle and failure policy (PRODUCT.md NFR-MAINT-004, NFR-MAINT-006, CTX-007).

Flushing and shutting down, what happens when a sink fails, fan-out isolation, and
carrying ambient context into worker threads.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

import obslog
import obslog.core.notices as notices_module
import obslog.core.provider as provider_module
from obslog.core.context import get_context
from obslog.processors import Enrich
from obslog.sinks import Batching, Multi, Pipeline
from obslog.testing import MemorySink


class Tracking:
    """A sink that records the lifecycle calls it receives."""

    def __init__(self, *, closer: str = "close", fail_on: str | None = None) -> None:
        self.calls: list[str] = []
        self.records: list[object] = []
        self._fail_on = fail_on
        setattr(self, closer, lambda: self._call(closer))

    def emit(self, record: object) -> None:
        self.records.append(record)

    def flush(self) -> None:
        self._call("flush")

    def _call(self, name: str) -> None:
        self.calls.append(name)
        if name == self._fail_on:
            raise OSError(f"{name} failed")


class Boom:
    def emit(self, record: object) -> None:
        raise RuntimeError("boom")


# -- flush and shutdown ----------------------------------------------------


def test_flush_and_shutdown_reach_every_sink() -> None:
    first, second = Tracking(), Tracking(closer="shutdown")
    provider = obslog.Telemetry(sinks=[first, second])

    provider.flush()
    assert (first.calls, second.calls) == (["flush"], ["flush"])
    provider.shutdown()
    assert first.calls == ["flush", "flush", "close"]
    assert second.calls == ["flush", "flush", "shutdown"]  # an Exporter's own closer
    provider.shutdown()  # harmless to repeat


def test_one_sink_failing_to_flush_or_close_does_not_stop_the_others() -> None:
    broken, healthy = Tracking(fail_on="flush"), Tracking()
    provider = obslog.Telemetry(sinks=[broken, healthy])

    provider.shutdown()  # must not raise
    assert healthy.calls == ["flush", "close"]


def test_processors_do_not_hide_sinks_from_flush_and_shutdown() -> None:
    # With processors the provider wraps its sinks in Pipeline(Multi(...)).
    first, second = Tracking(), Tracking()
    provider = obslog.Telemetry(sinks=[first, second], processors=[Enrich(region="eu")])

    provider.shutdown()
    assert (first.calls, second.calls) == (["flush", "close"], ["flush", "close"])


def test_sinks_without_lifecycle_methods_are_fine() -> None:
    provider = obslog.Telemetry(sinks=[MemorySink()])
    provider.flush()
    provider.shutdown()
    Pipeline([], MemorySink()).close()
    Multi(MemorySink()).flush()


def test_reconfigure_flushes_the_sinks_it_replaces() -> None:
    delivered = MemorySink()
    batching = Batching(delivered, max_batch=100)
    try:
        obslog.configure(level="INFO", sinks=[batching])
        obslog.get_logger("t").info("buffered")
        assert delivered.records == []

        obslog.configure(level="INFO", sinks=[MemorySink()])  # the old graph is left behind
        assert [record.event for record in delivered.records] == ["buffered"]
    finally:
        batching.close()


def test_module_level_flush_and_shutdown_use_the_default_provider() -> None:
    obslog.flush()  # no default provider yet: nothing to do ...
    obslog.shutdown()
    assert provider_module._default is None  # ... and none is created just to flush it

    sink = Tracking()
    obslog.configure(sinks=[sink])
    obslog.flush()
    obslog.shutdown()
    assert sink.calls == ["flush", "flush", "close"]


# -- failure policy --------------------------------------------------------


def test_on_error_receives_the_sink_the_exception_and_the_record(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[tuple[str, str, str]] = []
    healthy = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE",
        sinks=[Boom(), healthy],
        on_error=lambda sink, exc, record: seen.append(
            (type(sink).__name__, str(exc), record.event)
        ),
    )
    provider.get_logger("t").info("order.completed")

    assert seen == [("Boom", "boom", "order.completed")]
    assert len(healthy.records) == 1
    assert provider.stats() == {"sink_errors": 1}
    assert capsys.readouterr().err == ""  # the callback replaces the default notice


def test_a_failing_on_error_callback_is_ignored_too() -> None:
    def broken(sink: object, exc: Exception, record: object) -> None:
        raise ValueError("the callback is broken as well")

    provider = obslog.Telemetry(level="TRACE", sinks=[Boom()], on_error=broken)
    provider.get_logger("t").info("e")  # must not raise
    assert provider.stats()["sink_errors"] == 1


def test_sink_failure_notices_are_rate_limited(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [1000.0]
    monkeypatch.setattr(notices_module.time, "monotonic", lambda: now[0])
    provider = obslog.Telemetry(level="TRACE", sinks=[Boom()])
    log = provider.get_logger("t")

    for _ in range(1000):
        log.info("e")
    assert capsys.readouterr().err.count("\n") == 1  # not one line per record

    now[0] += 6.0
    log.info("e")
    notice = capsys.readouterr().err
    assert notice.count("\n") == 1
    assert "(and 999 more since the last notice)" in notice
    assert provider.stats()["sink_errors"] == 1001


def test_fan_out_delivers_to_every_sink_even_when_one_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # With processors configured, sinks sit behind a Multi: isolation must hold there.
    healthy = MemorySink()
    provider = obslog.Telemetry(
        level="TRACE", sinks=[Boom(), healthy], processors=[Enrich(region="eu")]
    )
    provider.get_logger("t").info("e")

    assert len(healthy.records) == 1
    assert "failed: RuntimeError: boom" in capsys.readouterr().err


def test_multi_raises_the_first_failure_after_delivering_to_all() -> None:
    first, last = MemorySink(), MemorySink()
    multi = Multi(first, Boom(), last)
    record = object()

    with pytest.raises(RuntimeError, match="boom"):
        multi.emit(record)  # type: ignore[arg-type]
    assert (first.records, last.records) == ([record], [record])


def test_multi_closes_exporters_through_shutdown() -> None:
    plain, exporter = Tracking(), Tracking(closer="shutdown")
    Multi(plain, exporter).close()
    assert (plain.calls, exporter.calls) == (["close"], ["shutdown"])


# -- carrying context into threads -----------------------------------------


def test_propagate_carries_context_into_a_worker_thread() -> None:
    def work(tag: str) -> tuple[str, object]:
        return tag, get_context().get("execution_id")

    with ThreadPoolExecutor(1) as pool, obslog.context(execution_id="root-1"):
        plain = pool.submit(work, "plain").result()
        carried = pool.submit(obslog.propagate(work), "carried").result()

    assert plain == ("plain", None)  # a new thread starts with an empty context
    assert carried == ("carried", "root-1")


def test_propagated_callable_is_reusable_and_keeps_changes_to_itself() -> None:
    def work(extra: int) -> dict[str, object]:
        with obslog.context(extra=extra):
            return dict(get_context())

    with obslog.context(execution_id="root"):
        task = obslog.propagate(work)

    assert task.__name__ == "work"
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(task, range(8)))  # the same wrapper, concurrently
    assert results == [{"execution_id": "root", "extra": n} for n in range(8)]
    assert dict(get_context()) == {}  # nothing leaked back to the caller


def test_propagate_keeps_a_worker_inside_its_execution_tree() -> None:
    sink = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("t")

    def resize() -> None:
        with log.operation("resize"):
            log.info("resized")

    with ThreadPoolExecutor(1) as pool, obslog.context(execution_id="request"):
        pool.submit(obslog.propagate(resize)).result()

    keys = {record.root_execution or record.execution_id for record in sink.records}
    assert keys == {"request"}


def test_propagated_callable_can_run_on_several_threads_at_once() -> None:
    import threading

    together = threading.Barrier(4, timeout=10)

    def work() -> object:
        together.wait()  # all four are inside the callable at the same moment
        return get_context().get("execution_id")

    with obslog.context(execution_id="root"):
        task = obslog.propagate(work)
    with ThreadPoolExecutor(4) as pool:
        futures = [pool.submit(task) for _ in range(4)]
        assert [future.result() for future in futures] == ["root"] * 4
