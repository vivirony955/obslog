"""Production hardening (PRODUCT.md DIAG-016, DIAG-017, API-021, NFR-MAINT-007).

Memory bounded in bytes, background incident delivery, fork safety, the process hooks,
and the sinks' lifecycle: each tested where it can fail.
"""

from __future__ import annotations

import gc
import json
import os
import signal
import sys
import threading
import time
import weakref
from pathlib import Path

import pytest

import obslog
from obslog.core import forksafe
from obslog.core.record import Record
from obslog.diagnostics import FlightRecorder, Incident, IncidentDirectory
from obslog.diagnostics import recorder as recorder_module
from obslog.sinks import Batching, File
from obslog.testing import MemorySink, SequentialIds

HAS_FORK = hasattr(os, "fork")


def _wait_for(condition: object, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():  # type: ignore[operator]
            return True
        time.sleep(0.005)
    return bool(condition())  # type: ignore[operator]


def _record(**fields: object) -> Record:
    log_sink = MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[log_sink]).get_logger("t").debug("e", **fields)
    return log_sink.records[0]


# -- the size of a record (DIAG-016) -----------------------------------------


def test_record_size_grows_with_what_it_carries() -> None:
    small = _record(n=1)._approx_bytes()
    text = _record(body="x" * 10_000)._approx_bytes()
    nested = _record(body={"rows": [{"id": n, "name": "x" * 20} for n in range(50)]})
    assert 500 < small < 2_000
    assert 10_000 < text < 12_000
    assert nested._approx_bytes() > small + 50 * 20


def test_weighing_a_record_is_bounded_work_whatever_it_holds() -> None:
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    deep: list[object] = []
    current = deep
    for _ in range(10_000):
        nxt: list[object] = []
        current.append(nxt)
        current = nxt
    huge = list(range(1_000_000))
    for value in (cyclic, deep, huge, object()):
        started = time.perf_counter()
        assert _record(body=value)._approx_bytes() > 0
        assert time.perf_counter() - started < 0.5  # a budget, not a full walk


# -- the recorder bounded in bytes ---------------------------------------------


def _recorder_rig(**options: object) -> tuple[FlightRecorder, obslog.Logger, list[Incident]]:
    deliveries: list[Incident] = []
    options.setdefault("on_incident", deliveries.append)
    recorder = FlightRecorder(MemorySink(), **options)  # type: ignore[arg-type]
    log = obslog.Telemetry(
        level="TRACE", sinks=[recorder], id_generator=SequentialIds()
    ).get_logger("app")
    return recorder, log, deliveries


def _gauges_match(recorder: FlightRecorder) -> None:
    with recorder._lock:
        groups = list(recorder._groups.values())
    assert recorder.stats()["bytes"] == sum(entry.size for g in groups for entry in g.entries)
    assert recorder.stats()["buffered"] == sum(len(g.entries) for g in groups)


def test_byte_bound_evicts_least_recently_active_trees() -> None:
    recorder, log, _ = _recorder_rig(max_bytes=60_000)
    for n in range(20):
        with obslog.context(execution_id=f"req-{n}"):
            log.debug("payload", body="x" * 5_000)
    stats = recorder.stats()
    assert stats["bytes"] <= 60_000
    assert stats["dropped"] > 0
    assert stats["trees"] < 20
    _gauges_match(recorder)


def test_a_tree_larger_than_the_bound_keeps_its_newest_records() -> None:
    recorder, log, deliveries = _recorder_rig(max_bytes=30_000)
    with obslog.context(execution_id="req"):
        for n in range(10):
            log.debug("chunk", n=n, body="x" * 5_000)
        log.error("boom")
    [incident] = deliveries
    kept = [record.metadata["n"] for record in incident.records if record.event == "chunk"]
    assert kept == sorted(kept) and kept[-1] == 9  # the oldest went first
    assert incident.truncated == 10 - len(kept)  # and the incident says so (DIAG-012)
    _gauges_match(recorder)


def test_a_single_record_larger_than_the_bound_is_still_retained() -> None:
    recorder, log, deliveries = _recorder_rig(max_bytes=1_000)
    with obslog.context(execution_id="req"):
        log.error("boom", body="x" * 50_000)
    assert [record.event for record in deliveries[0].records] == ["boom"]
    _gauges_match(recorder)


def test_bytes_are_not_counted_without_a_byte_bound() -> None:
    recorder, log, _ = _recorder_rig(max_bytes=None)
    log.debug("payload", body="x" * 50_000)
    assert recorder.stats()["bytes"] == 0
    assert recorder.stats()["buffered"] == 1


@pytest.mark.parametrize(
    ("options", "message"),
    [({"max_bytes": 0}, "max_bytes"), ({"delivery": "later"}, "delivery")],
)
def test_new_options_fail_fast(options: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        FlightRecorder(**options)  # type: ignore[arg-type]


# -- background delivery (DIAG-017) --------------------------------------------


def test_background_handlers_run_off_the_emitting_thread_in_order() -> None:
    threads: list[str] = []
    deliveries: list[Incident] = []

    def handler(incident: Incident) -> None:
        threads.append(threading.current_thread().name)
        deliveries.append(incident)

    recorder, log, _ = _recorder_rig(on_incident=handler, delivery="background")
    with obslog.context(execution_id="req"):
        log.debug("detail")
        log.error("boom")
        log.info("aftermath")
    recorder.flush()

    assert [incident.final for incident in deliveries] == [False, True]
    assert {incident.incident_id for incident in deliveries} == {deliveries[0].incident_id}
    assert set(threads) == {"obslog-incidents"}
    recorder.close()


def test_background_delivery_settles_a_window_while_nothing_is_emitted() -> None:
    recorder, log, deliveries = _recorder_rig(delivery="background", linger=0.05)
    with obslog.context(execution_id="req"):
        log.error("boom")
    # No further record arrives; the delivery thread settles the window by itself.
    assert _wait_for(lambda: len(deliveries) == 2)
    assert deliveries[-1].final
    recorder.close()


def test_a_slow_handler_does_not_hold_up_the_application() -> None:
    release = threading.Event()

    def slow(incident: Incident) -> None:
        release.wait(5)

    recorder, log, _ = _recorder_rig(
        on_incident=slow, delivery="background", linger=0, dedup_interval=0
    )
    started = time.perf_counter()
    for n in range(20):
        with obslog.context(execution_id=f"req-{n}"):
            log.error("boom")
    assert time.perf_counter() - started < 1.0
    release.set()
    recorder.close()


def test_a_full_delivery_queue_counts_what_it_drops(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder_module, "_MAX_PENDING", 3)
    release = threading.Event()
    entered = threading.Event()

    def stuck(incident: Incident) -> None:
        entered.set()
        release.wait(5)

    recorder, log, _ = _recorder_rig(
        on_incident=stuck,
        delivery="background",
        linger=0,
        dedup_interval=0,
        max_incidents_per_minute=1000,
    )
    with obslog.context(execution_id="first"):
        log.error("boom")
    assert entered.wait(5)  # the thread is busy with the first one
    for n in range(10):
        with obslog.context(execution_id=f"req-{n}"):
            log.error("boom")
    stats = recorder.stats()
    assert (stats["pending"], stats["undelivered"]) == (3, 7)
    release.set()
    recorder.close()


def test_flush_waits_for_a_delivery_in_progress() -> None:
    delivered: list[str] = []
    entered = threading.Event()

    def slow(incident: Incident) -> None:
        entered.set()
        time.sleep(0.2)
        delivered.append(incident.incident_id)

    recorder, log, _ = _recorder_rig(on_incident=slow, delivery="background", linger=0)
    log.error("boom")
    assert entered.wait(5)
    recorder.flush()
    assert len(delivered) == 1
    recorder.close()


def test_flush_gives_up_on_a_handler_that_never_returns(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder_module, "_DRAIN_TIMEOUT", 0.1)
    release = threading.Event()
    recorder, log, _ = _recorder_rig(
        on_incident=lambda incident: release.wait(5), delivery="background", linger=0
    )
    log.error("boom")
    started = time.perf_counter()
    recorder.flush()  # a hung handler must not hang shutdown
    assert time.perf_counter() - started < 2.0
    release.set()
    recorder.close()


def test_a_handler_that_flushes_on_the_delivery_thread_does_not_deadlock() -> None:
    calls: list[bool] = []

    def flushing(incident: Incident) -> None:
        calls.append(incident.final)
        recorder.flush()

    recorder, log, _ = _recorder_rig(on_incident=flushing, delivery="background")
    with obslog.context(execution_id="req"):
        log.error("boom")
    assert _wait_for(lambda: len(calls) == 2)
    recorder.close()


def test_close_stops_the_thread_and_a_later_incident_starts_another() -> None:
    recorder, log, deliveries = _recorder_rig(delivery="background", linger=0)
    log.error("first")
    recorder.flush()
    courier = recorder._courier
    assert courier is not None
    recorder.close()
    assert not courier.is_alive()

    with obslog.context(execution_id="later"):
        log.error("second")
    recorder.flush()
    assert [incident.records[-1].event for incident in deliveries] == ["first", "second"]
    recorder.close()


def test_an_abandoned_background_recorder_stops_its_thread() -> None:
    recorder, log, _ = _recorder_rig(delivery="background", linger=0)
    log.error("boom")
    recorder.flush()
    courier = recorder._courier
    reference = weakref.ref(recorder)
    del recorder, log
    gc.collect()
    assert reference() is None
    assert courier is not None
    courier.join(5)
    assert not courier.is_alive()


def test_recorder_failure_notices_are_rate_limited(capsys: pytest.CaptureFixture[str]) -> None:
    def broken(record: object) -> bool:
        raise RuntimeError("bad predicate")

    _, log, _ = _recorder_rig(trigger=broken)
    for _ in range(100):
        log.info("e")
    assert capsys.readouterr().err.count("flight recorder trigger failed") == 1


# -- IncidentDirectory -----------------------------------------------------------


def test_incident_directory_lists_the_directory_only_now_and_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listings: list[int] = []
    original = IncidentDirectory._list

    def counting(self: IncidentDirectory) -> None:
        listings.append(1)
        original(self)

    monkeypatch.setattr(IncidentDirectory, "_list", counting)
    directory = IncidentDirectory(tmp_path, max_files=5)
    for n in range(100):
        directory(Incident(incident_id=f"inc-{n:03d}", fingerprint="f", records=()))
    assert len(listings) <= 5  # not once per write
    names = sorted(path.name for path in tmp_path.iterdir())
    assert names == [f"inc-{n:03d}.json" for n in range(95, 100)]


def test_processes_sharing_an_incident_directory_keep_it_bounded(tmp_path: Path) -> None:
    workers = [IncidentDirectory(tmp_path, max_files=10) for _ in range(4)]
    for n in range(200):
        workers[n % 4](Incident(incident_id=f"w{n % 4}-{n:03d}", fingerprint="f", records=()))
    assert len(list(tmp_path.glob("*.json"))) <= 10 + 4 * IncidentDirectory._RESCAN


def test_incident_directory_survives_its_directory_being_removed(tmp_path: Path) -> None:
    target = tmp_path / "incidents"
    directory = IncidentDirectory(target, fsync=True)
    directory(Incident(incident_id="a", fingerprint="f", records=()))
    for path in target.iterdir():
        path.unlink()
    target.rmdir()
    directory(Incident(incident_id="b", fingerprint="f", records=()))
    assert json.loads((target / "b.json").read_text(encoding="utf-8"))["incident_id"] == "b"


# -- Batching ------------------------------------------------------------------


def test_batching_counts_records_a_failing_downstream_cost() -> None:
    class Refusing:
        def emit(self, record: object) -> None:
            raise ConnectionError("down")

    batching = Batching(Refusing(), max_batch=2)
    provider = obslog.Telemetry(level="TRACE", sinks=[batching], on_error=lambda *a: None)
    log = provider.get_logger("t")
    for _ in range(4):
        log.info("e")
    stats = batching.stats()
    assert (stats["dropped"], stats["delivered"], stats["batches"]) == (4, 0, 0)
    assert provider.stats()["sink_errors"] == 2


def test_batching_passes_flush_and_close_on_to_its_sink() -> None:
    calls: list[str] = []

    class Downstream:
        def emit(self, record: object) -> None: ...

        def flush(self) -> None:
            calls.append("flush")

        def shutdown(self) -> None:
            calls.append("shutdown")

    batching = Batching(Downstream())
    batching.flush()
    batching.close()
    assert calls == ["flush", "flush", "shutdown"]


def test_an_abandoned_batching_sink_is_collected_and_its_thread_stops() -> None:
    batching = Batching(MemorySink(), flush_interval=0.01)
    timer = batching._timer
    reference = weakref.ref(batching)
    del batching
    gc.collect()
    assert reference() is None  # neither atexit nor the thread keeps it alive
    assert timer is not None
    timer.join(5)
    assert not timer.is_alive()


# -- File ----------------------------------------------------------------------


def test_file_sink_path_can_name_the_process(tmp_path: Path) -> None:
    sink = File(tmp_path / "app-{pid}.jsonl")
    obslog.Telemetry(sinks=[sink]).get_logger("t").info("e")
    sink.close()
    assert sink.path == tmp_path / f"app-{os.getpid()}.jsonl"
    assert sink.path.read_text(encoding="utf-8").count("\n") == 1


# -- fork safety (NFR-MAINT-007) ----------------------------------------------------


def test_forksafe_runs_every_hook_even_when_one_fails() -> None:
    calls: list[str] = []

    class Good:
        def _after_fork(self) -> None:
            calls.append("good")

    class Bad:
        def _after_fork(self) -> None:
            raise RuntimeError("cannot start over")

    good, bad = Good(), Bad()
    forksafe.track(bad)
    forksafe.track(good)
    forksafe.reinitialize()
    assert calls == ["good"]


def test_a_reset_provider_reports_its_own_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = obslog.Telemetry()
    parent = provider.resource["process.pid"]
    monkeypatch.setattr(os, "getpid", lambda: parent + 1)  # type: ignore[operator]
    provider._after_fork()
    assert provider.resource["process.pid"] == parent + 1  # type: ignore[operator]

    fixed = obslog.Telemetry(resource={"service.name": "x"})
    fixed._after_fork()
    assert "process.pid" not in fixed.resource  # an application's resource is its own


@pytest.mark.skipif(not HAS_FORK, reason="os.fork is not available on this platform")
def test_a_forked_worker_starts_clean(tmp_path: Path) -> None:
    deliveries: list[Incident] = []
    recorder = FlightRecorder(MemorySink(), on_incident=deliveries.append)
    batching = Batching(File(tmp_path / "w-{pid}.jsonl"), max_batch=100)
    provider = obslog.Telemetry(level="DEBUG", sinks=[recorder, batching])
    log = provider.get_logger("app")
    with obslog.context(execution_id="parent"):
        log.debug("parent.detail")
        log.error("parent.boom")
    parent_pid = os.getpid()

    child = os.fork()
    if child == 0:  # pragma: no cover - runs in the child
        status = 0
        try:
            checks = [
                recorder.stats()["buffered"] == 0,
                recorder.stats()["open"] == 0,
                batching.stats()["buffered"] == 0,
                provider.resource["process.pid"] == os.getpid(),
            ]
            log.error("child.boom")
            checks.append(deliveries[-1].records[-1].event == "child.boom")
            batching.close()
            mine = tmp_path / f"w-{os.getpid()}.jsonl"
            checks.append(mine.read_text(encoding="utf-8").count("child.boom") == 1)
            status = 0 if all(checks) else 1 + checks.index(False)
        except BaseException:
            status = 99
        os._exit(status)
    _, code = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(code) == 0
    batching.close()
    parent_file = tmp_path / f"w-{parent_pid}.jsonl"
    assert "child.boom" not in parent_file.read_text(encoding="utf-8")


# -- process hooks (API-021) -----------------------------------------------------


@pytest.fixture
def hooks_capture() -> tuple[obslog.Telemetry, MemorySink]:
    sink = MemorySink()
    return obslog.Telemetry(level="TRACE", sinks=[sink]), sink


def test_an_unhandled_exception_is_recorded_before_the_previous_hook_runs(
    hooks_capture: tuple[obslog.Telemetry, MemorySink], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider, sink = hooks_capture
    seen: list[str] = []
    monkeypatch.setattr(sys, "excepthook", lambda kind, exc, tb: seen.append(kind.__name__))
    uninstall = obslog.install_hooks(telemetry=provider, threads=False, signals=())
    try:
        try:
            raise ValueError("nobody caught me")
        except ValueError as exc:
            sys.excepthook(type(exc), exc, exc.__traceback__)
    finally:
        uninstall()

    [record] = sink.records
    assert (record.event, record.level) == ("unhandled.exception", "CRITICAL")
    assert record.error is not None and "nobody caught me" in str(record.error["stack"])
    assert seen == ["ValueError"]
    assert sys.excepthook is not None and "on_unhandled" not in repr(sys.excepthook)


def test_an_exception_that_ends_a_thread_is_recorded(
    hooks_capture: tuple[obslog.Telemetry, MemorySink],
) -> None:
    provider, sink = hooks_capture
    previous = threading.excepthook
    seen: list[str] = []
    threading.excepthook = lambda args: seen.append(args.exc_type.__name__)
    uninstall = obslog.install_hooks(telemetry=provider, excepthook=False, signals=())
    try:

        def work() -> None:
            raise KeyError("missing")

        worker = threading.Thread(target=work, name="resizer")
        worker.start()
        worker.join()
    finally:
        uninstall()
        threading.excepthook = previous

    [record] = sink.records
    assert (record.event, record.level) == ("unhandled.exception", "ERROR")
    assert record.metadata == {"thread": "resizer"}
    assert seen == ["KeyError"]


@pytest.mark.skipif(not hasattr(signal, "raise_signal"), reason="needs signal.raise_signal")
def test_a_signal_shuts_down_and_then_runs_the_previous_handler(
    hooks_capture: tuple[obslog.Telemetry, MemorySink],
) -> None:
    provider, sink = hooks_capture
    shut: list[str] = []
    sink.close = lambda: shut.append("closed")  # type: ignore[attr-defined]
    seen: list[int] = []
    original = signal.signal(signal.SIGTERM, lambda signum, frame: seen.append(signum))
    uninstall = obslog.install_hooks(telemetry=provider, excepthook=False, threads=False)
    try:
        signal.raise_signal(signal.SIGTERM)
    finally:
        uninstall()
        restored = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, original)

    assert [record.event for record in sink.records] == ["process.signal"]
    assert sink.records[0].metadata == {"signal": "SIGTERM"}
    assert shut == ["closed"]
    assert seen == [signal.SIGTERM]
    assert callable(restored) and "on_signal" not in repr(restored)


def test_a_zero_dedup_interval_never_suppresses_out_of_order_triggers() -> None:
    # Records are timestamped before the recorder's lock is taken, so on a busy host a
    # trigger can arrive carrying a slightly older time than the one before it.
    recorder, _, deliveries = _recorder_rig(dedup_interval=0, linger=0)
    for execution, monotonic in (("a", 2_000), ("b", 1_000)):
        base = _record()
        recorder.emit(
            base._evolve(
                event="boom",
                level="ERROR",
                severity_number=17,
                severity_text="ERROR",
                execution_id=execution,
                timestamp_monotonic_ns=monotonic,
            )
        )
    assert len(deliveries) == 2
    assert recorder.stats()["suppressed"] == 0
