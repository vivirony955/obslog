"""Crash ring (PRODUCT.md DIAG-018)."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import obslog
from obslog.cli import main
from obslog.diagnostics import CrashRing, read_ring
from obslog.diagnostics import ring as ring_module

SOURCE = Path(obslog.__file__).resolve().parents[1]


def _logger(ring: CrashRing) -> obslog.Logger:
    return obslog.Telemetry(level="TRACE", sinks=[ring]).get_logger("app")


def test_records_written_to_a_ring_are_read_back_in_order(tmp_path: Path) -> None:
    ring = CrashRing(tmp_path / "app.ring")
    log = _logger(ring)
    for n in range(10):
        log.debug("step", n=n)
    records = read_ring(ring.path)  # readable while the process still has it open
    assert [record.metadata["n"] for record in records] == list(range(10))  # type: ignore[index]
    assert ring.stats()["written"] == 10
    ring.close()


def test_a_full_ring_keeps_the_newest_records(tmp_path: Path) -> None:
    ring = CrashRing(tmp_path / "app.ring", size=16 * 1024)
    log = _logger(ring)
    for n in range(500):
        log.debug("step", n=n, payload="x" * 40)
    ring.close()
    kept = [record.metadata["n"] for record in read_ring(ring.path)]  # type: ignore[index]
    assert kept[-1] == 499
    assert kept == sorted(kept)
    assert 20 < len(kept) < 500  # how many fit depends on the platform's record sizes
    assert ring.stats()["wrapped"] > 0


@pytest.mark.parametrize("seed", range(5))
def test_recovery_returns_only_genuine_records_in_order(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    ring = CrashRing(tmp_path / "app.ring", size=16 * 1024)
    log = _logger(ring)
    written = []
    for n in range(rng.randint(50, 800)):
        log.debug("step", n=n, payload="y" * rng.randint(0, 1500))
        written.append(n)
    ring.close()
    recovered = [record.metadata["n"] for record in read_ring(ring.path)]  # type: ignore[index]
    assert recovered, "the newest record always survives"
    assert recovered[-1] == written[-1]
    assert recovered == sorted(set(recovered))  # in order, nothing twice
    assert set(recovered) <= set(written)


def test_a_damaged_entry_is_skipped_and_the_rest_recovered(tmp_path: Path) -> None:
    ring = CrashRing(tmp_path / "app.ring")
    log = _logger(ring)
    for n in range(5):
        log.debug("step", n=n)
    ring.close()
    raw = bytearray(ring.path.read_bytes())
    third = raw.find(b'"n":2')
    raw[third + 4] = ord("9")  # as if the process died in the middle of that write
    ring.path.write_bytes(bytes(raw))
    assert [record.metadata["n"] for record in read_ring(ring.path)] == [0, 1, 3, 4]  # type: ignore[index]


def test_the_previous_ring_is_kept_not_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "app.ring"
    first = CrashRing(path)
    _logger(first).error("crashed.here")
    first.close()

    second = CrashRing(path)  # the restarted process
    _logger(second).info("started.again")
    second.close()

    assert [record.event for record in read_ring(f"{path}.prev")] == ["crashed.here"]
    assert [record.event for record in read_ring(path)] == ["started.again"]


def test_ring_limits_and_bad_input(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="size"):
        CrashRing(tmp_path / "small.ring", size=1024)
    ring = CrashRing(tmp_path / "app.ring", size=16 * 1024)
    log = _logger(ring)
    log.debug("huge", body="z" * 20_000)
    assert ring.stats()["oversize"] == 1
    ring.close()
    log.debug("after.close")  # ignored, never raises
    assert read_ring(ring.path) == []

    not_a_ring = tmp_path / "app.jsonl"
    not_a_ring.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="not an obslog crash ring"):
        read_ring(not_a_ring)


def test_a_ring_path_can_name_the_process(tmp_path: Path) -> None:
    ring = CrashRing(tmp_path / "app-{pid}.ring")
    assert ring.path == tmp_path / f"app-{os.getpid()}.ring"
    ring.close()


def test_a_failed_sync_is_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ring = CrashRing(tmp_path / "app.ring")

    class Broken:
        def flush(self) -> None:
            raise OSError("I/O error")

    real = ring._map
    ring._map = Broken()  # type: ignore[assignment]
    ring.flush()
    ring._map = real
    assert ring.stats()["failed"] == 1
    monkeypatch.setattr(ring_module, "_SYNC_INTERVAL", 0.0)
    _logger(ring).error("synced")  # an error record asks for a sync
    ring.close()


def test_configured_ring_holds_the_capture_level_already_redacted(tmp_path: Path) -> None:
    provider = obslog.configure_from_mapping(
        {
            "level": "INFO",
            "capture_level": "DEBUG",
            "crash_ring": str(tmp_path / "black-box.ring"),
            "crash_ring_bytes": 65536,
            "redact": ["card"],
            "sink": "stdout",
        }
    )
    log = obslog.get_logger("app")
    log.debug("gateway.call", card="4111-1111")
    provider.shutdown()
    [record] = read_ring(tmp_path / "black-box.ring")
    assert record.metadata == {"card": "***"}

    with pytest.raises(ValueError, match="crash_ring_bytes"):
        obslog.configure_from_mapping({"crash_ring": "x.ring", "crash_ring_bytes": 10})


def test_recover_after_a_hard_kill_shows_the_last_moments(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = """
        import os, obslog
        from obslog.diagnostics import CrashRing, FlightRecorder
        obslog.configure(level="DEBUG", sinks=[FlightRecorder(), CrashRing("app.ring")])
        log = obslog.get_logger("worker")
        with log.operation("import_batch", batch=41):
            log.debug("rows.loaded", rows=10_000)
            log.debug("transform.started", memory_mb=7_900)
            os._exit(137)  # the OOM killer: no error, no atexit, nothing in memory survives
    """
    run = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(SOURCE)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 137, run.stderr

    out_dir = tmp_path / "incidents"
    assert main(["recover", str(tmp_path / "app.ring"), "-o", str(out_dir)]) == 0
    assert "1 incident(s)" in capsys.readouterr().out  # no error was logged: one snapshot
    [path] = out_dir.glob("*.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["fingerprint"] == "last-moments"
    assert [record["event"] for record in document["records"]] == [
        "rows.loaded",
        "transform.started",
    ]
    [scope] = document["executions"]
    assert scope["status"] == "open"  # it was still running when it died


def test_recover_finds_the_failures_a_ring_holds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ring = CrashRing(tmp_path / "app.ring")
    log = _logger(ring)
    with obslog.context(execution_id="req"):
        log.debug("detail")
        log.error("boom", error_code="E1")
    ring.close()

    assert main(["recover", str(ring.path), "--json"]) == 0
    documents = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [document["fingerprint"] for document in documents] == ["boom:E1", "last-moments"]
    assert main(["recover", str(tmp_path / "missing.ring")]) == 2


@pytest.mark.skipif(not hasattr(os, "fork"), reason="os.fork is not available on this platform")
def test_a_forked_child_writes_a_ring_of_its_own(tmp_path: Path) -> None:
    ring = CrashRing(tmp_path / "app.ring")
    log = _logger(ring)
    log.info("parent.before")
    child = os.fork()
    if child == 0:  # pragma: no cover - runs in the child
        log.info("child.only")
        ring.close()
        os._exit(0)
    _, status = os.waitpid(child, 0)
    assert os.waitstatus_to_exitcode(status) == 0
    log.info("parent.after")
    ring.close()
    assert [r.event for r in read_ring(tmp_path / "app.ring")] == ["parent.before", "parent.after"]
    assert [r.event for r in read_ring(tmp_path / f"app.ring.{child}")] == ["child.only"]
