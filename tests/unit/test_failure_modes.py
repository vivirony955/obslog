"""Failure modes: what the evidence survives (PRODUCT.md NFR-MAINT-008).

Each test puts the SDK in a situation production will — a full disk, a process killed
without warning, a container stop, an exception nobody caught, a storm of threads — and
checks what is left afterwards. The results are summarized in the production guide's
"What survives what" table; a change that breaks one of them changes that table.

The process tests run a short script in a child interpreter, so the child really dies.
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

import obslog
from obslog.diagnostics import FlightRecorder, Incident, IncidentDirectory
from obslog.sinks import File
from obslog.testing import MemorySink

SOURCE = Path(obslog.__file__).resolve().parents[1]
#: Exit statuses a process killed by SIGTERM reports: by the signal (POSIX), or with the
#: signal number as its exit code (Windows' TerminateProcess).
TERMINATED = {-signal.SIGTERM, signal.SIGTERM}


def _run(script: str, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "PYTHONPATH": str(SOURCE)}
    return subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _events(path: Path) -> list[str]:
    if not path.exists():
        return []
    return [json.loads(line)["event"] for line in path.read_text(encoding="utf-8").splitlines()]


# -- a full disk --------------------------------------------------------------


def test_a_full_disk_neither_raises_nor_costs_the_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = File(tmp_path / "app.jsonl")

    def disk_full(data: bytes) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(live, "_write", disk_full)
    incidents: list[Incident] = []
    recorder = FlightRecorder(live, on_incident=incidents.append)
    provider = obslog.Telemetry(level="DEBUG", sinks=[recorder], on_error=lambda *a: None)
    log = provider.get_logger("app")
    with obslog.context(execution_id="req"):
        log.debug("detail")
        log.error("boom")  # the release hits the full disk

    assert provider.stats()["sink_errors"] == 1
    assert [record.event for record in incidents[0].records] == ["detail", "boom"]
    live.close()


# -- a process killed without warning ---------------------------------------------


def test_a_hard_kill_right_after_a_failure_leaves_the_incident_on_disk(
    tmp_path: Path,
) -> None:
    run = _run(
        """
        import os, obslog
        from obslog.diagnostics import FlightRecorder, IncidentDirectory
        recorder = FlightRecorder(on_incident=IncidentDirectory("incidents"))
        obslog.configure(level="DEBUG", sinks=[recorder])
        log = obslog.get_logger("app")
        with obslog.context(execution_id="req"):
            log.debug("cart.loaded", items=3)
            log.error("charge.failed")
            os._exit(137)  # no atexit, no flush, no finally: as SIGKILL or the OOM killer
        """,
        tmp_path,
    )
    assert run.returncode == 137, run.stderr
    [path] = (tmp_path / "incidents").glob("*.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["final"] is False  # the first delivery, made at the trigger
    assert [record["event"] for record in document["records"]] == ["cart.loaded", "charge.failed"]


# -- a container stop -----------------------------------------------------------------

_STOPPED = """
import signal, obslog
from obslog.sinks import Batching, File
obslog.configure(sinks=[Batching(File("app.jsonl"), max_batch=1000)])
if {hooks}:
    obslog.install_hooks()
log = obslog.get_logger("app")
for n in range(5):
    log.info("work.done", n=n)
signal.raise_signal(signal.SIGTERM)  # what `docker stop` and Kubernetes send
log.info("never.reached")
"""


@pytest.mark.skipif(not hasattr(signal, "raise_signal"), reason="needs signal.raise_signal")
def test_a_stop_signal_loses_buffered_records_without_the_hooks(tmp_path: Path) -> None:
    run = _run(_STOPPED.format(hooks=False), tmp_path)
    assert run.returncode != 0
    assert _events(tmp_path / "app.jsonl") == []  # the default action skips atexit


@pytest.mark.skipif(not hasattr(signal, "raise_signal"), reason="needs signal.raise_signal")
def test_a_stop_signal_delivers_buffered_records_with_the_hooks(tmp_path: Path) -> None:
    run = _run(_STOPPED.format(hooks=True), tmp_path)
    assert run.returncode in TERMINATED, run.stderr  # still ends as the signal says
    assert _events(tmp_path / "app.jsonl") == ["work.done"] * 5 + ["process.signal"]


# -- an exception nobody caught ---------------------------------------------------------


def test_an_uncaught_exception_is_recorded_with_the_hooks(tmp_path: Path) -> None:
    run = _run(
        """
        import obslog
        from obslog.sinks import File
        obslog.configure(sinks=[File("app.jsonl")])
        obslog.install_hooks(signals=())
        raise RuntimeError("config file missing")
        """,
        tmp_path,
    )
    assert run.returncode == 1
    assert "RuntimeError: config file missing" in run.stderr  # the previous hook still ran
    [line] = (tmp_path / "app.jsonl").read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert (record["event"], record["level"]) == ("unhandled.exception", "CRITICAL")
    assert "config file missing" in record["error"]["message"]


# -- a storm of threads -----------------------------------------------------------------


@pytest.mark.parametrize("delivery", ["inline", "background"])
def test_a_thread_storm_keeps_every_bound(delivery: str, tmp_path: Path) -> None:
    live = MemorySink()
    deliveries: list[Incident] = []
    lock = threading.Lock()

    def collect(incident: Incident) -> None:
        with lock:
            deliveries.append(incident)

    recorder = FlightRecorder(
        live,
        on_incident=[collect, IncidentDirectory(tmp_path, max_files=20)],
        delivery=delivery,
        max_records=500,
        max_bytes=400_000,
        max_records_per_tree=40,
        dedup_interval=0,
        max_incidents_per_minute=100_000,
    )
    log = obslog.Telemetry(level="TRACE", sinks=[recorder]).get_logger("app")
    workers, requests = 32, 60
    peak = {"buffered": 0, "bytes": 0}
    barrier = threading.Barrier(workers)

    def work(worker: int) -> None:
        barrier.wait()
        for n in range(requests):
            with log.operation("request", worker=worker, n=n):
                for step in range(5):
                    log.debug("step", step=step, payload="x" * 200)
                if n % 7 == 0:
                    log.error("boom", error_code="E_STORM")
            if n % 10 == 0:
                stats = recorder.stats()
                with lock:
                    peak["buffered"] = max(peak["buffered"], stats["buffered"])
                    peak["bytes"] = max(peak["bytes"], stats["bytes"])

    threads = [threading.Thread(target=work, args=(worker,)) for worker in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    recorder.flush()

    stats = recorder.stats()
    assert peak["buffered"] <= 500 and stats["buffered"] <= 500
    assert peak["bytes"] <= 400_000 and stats["bytes"] <= 400_000
    shipped = live.records
    assert len({id(record) for record in shipped}) == len(shipped)  # nothing twice
    failed = workers * len(range(0, requests, 7))
    first = [incident for incident in deliveries if not incident.final]
    final = [incident for incident in deliveries if incident.final]
    # Every failure raised one incident, delivered twice, unless the queue overflowed.
    assert len(first) + stats["undelivered"] >= failed
    unfinished = {i.incident_id for i in first} - {i.incident_id for i in final}
    assert len(unfinished) <= stats["undelivered"], (len(unfinished), stats)
    assert len(list(tmp_path.glob("*.json"))) <= 20 + IncidentDirectory._RESCAN
    assert stats["handler_errors"] == 0
    recorder.close()
