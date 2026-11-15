"""Reading stored records, and the command line (PRODUCT.md FR-030..033).

Evidence outlives the process that emitted it. These tests write a log the way an
application would, then work on the stored lines alone.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import obslog
from obslog import cli
from obslog.diagnostics import find_incidents, read_records, summarize
from obslog.sinks import File, Multi
from obslog.testing import FrozenClock, MemorySink, SequentialIds

SECOND = 1_000_000_000


def _scenario(log: obslog.Logger, clock: FrozenClock) -> None:
    """Three orders: one succeeds, two fail the same way; plus a line outside any."""
    log.info("service.started")
    for order, amount in ((1, 40), (2, 5000), (3, 9000)):
        with log.operation("handle_order", order_id=order):
            log.debug("cart.loaded", total=amount)
            try:
                with log.operation("charge"):
                    clock.advance(monotonic_ns=SECOND // 10)
                    if amount > 1000:
                        raise TimeoutError("gateway timed out")
            except TimeoutError as exc:
                # Handled inside the order's own scope, so it belongs to its tree.
                log.error("order.failed", error=exc, error_code="GATEWAY_TIMEOUT", order_id=order)
            else:
                log.info("order.completed", order_id=order)
        clock.advance(monotonic_ns=60 * SECOND)


def _write(path: Path, *, resource: dict[str, object] | None = None) -> list[object]:
    """Run the scenario into ``path``; return the records as they were in memory."""
    memory = MemorySink()
    clock = FrozenClock()
    sink = File(path)
    provider = obslog.Telemetry(
        level="TRACE",
        sinks=[Multi(sink, memory)],
        clock=clock,
        id_generator=SequentialIds(),
        resource=resource if resource is not None else {"service.name": "shop"},
    )
    _scenario(provider.get_logger("shop"), clock)
    sink.close()
    return list(memory.records)


@pytest.fixture
def log_file(tmp_path: Path) -> Path:
    path = tmp_path / "app.jsonl"
    _write(path)
    return path


def _run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    status = cli.main(list(argv), out=out)
    return status, out.getvalue()


# -- read_records ----------------------------------------------------------


def test_read_records_returns_what_was_emitted(tmp_path: Path) -> None:
    path = tmp_path / "app.jsonl"
    emitted = _write(path)

    assert list(read_records(path)) == emitted
    assert list(read_records(str(path))) == emitted
    with open(path, encoding="utf-8") as handle:  # any iterable of lines
        assert list(read_records(handle)) == emitted


def test_read_records_accepts_lines_bytes_and_objects(log_file: Path) -> None:
    first, second, third = log_file.read_text(encoding="utf-8").splitlines()[:3]
    records = list(read_records([first, second.encode("utf-8"), json.loads(third)]))
    assert [record.event for record in records] == ["service.started", "cart.loaded", "charge"]


def test_read_records_skips_what_is_not_a_record_unless_strict(log_file: Path) -> None:
    valid = log_file.read_text(encoding="utf-8").splitlines()[0]
    shared_stream = ["", "Starting server on :8080", '{"not": "an obslog record"}', "[1, 2]", valid]

    assert [record.event for record in read_records(shared_stream)] == ["service.started"]
    with pytest.raises(ValueError, match=r"<records>:2: not a JSON object"):
        list(read_records(shared_stream, strict=True))
    with pytest.raises(ValueError, match=r"<records>:1: missing required field"):
        list(read_records(['{"not": "an obslog record"}'], strict=True))


def test_read_records_sees_through_collector_prefixes_and_wrappers(log_file: Path) -> None:
    line = log_file.read_text(encoding="utf-8").splitlines()[0]
    kubernetes = f"2026-11-12T10:00:00.000000000Z stdout F {line}"
    docker = json.dumps({"log": line + "\n", "stream": "stderr", "time": "2026-11-12T10:00:00Z"})

    events = [record.event for record in read_records([kubernetes, docker])]
    assert events == ["service.started", "service.started"]


# -- find_incidents and summarize ------------------------------------------


def test_find_incidents_replays_stored_records(log_file: Path) -> None:
    incidents = find_incidents(read_records(log_file))

    # Offline nothing is withheld: both failures, though they share a fingerprint.
    assert [incident.incident_id for incident in incidents] == [
        "incident-000001",
        "incident-000002",
    ]
    assert all(incident.final for incident in incidents)
    assert [incident.fingerprint for incident in incidents] == ["charge:TimeoutError"] * 2
    first = incidents[0]
    assert [record.event for record in first.records] == [
        "cart.loaded",
        "charge",  # the trigger
        "order.failed",  # what followed: the application's own error record ...
        "handle_order",  # ... up to the end of the order's root operation
    ]
    assert first.root == "id-3"  # the second order's root operation
    assert first.to_dict()["error_codes"] == ["GATEWAY_TIMEOUT"]
    # The same input gives the same output, byte for byte.
    again = find_incidents(read_records(log_file))
    assert [i.to_json() for i in again] == [i.to_json() for i in incidents]


def test_find_incidents_takes_recorder_options_and_predicates(log_file: Path) -> None:
    def slow(record: object) -> bool:
        return (record.duration_ns or 0) >= SECOND // 10  # type: ignore[attr-defined]

    by_duration = find_incidents(read_records(log_file), trigger=slow, max_incident_records=2)
    assert len(by_duration) == 3  # every order's charge took 100 ms, failed or not
    assert all(len(incident.records) <= 2 for incident in by_duration)
    assert by_duration[0].truncated > 0


def test_find_incidents_keeps_processes_apart(tmp_path: Path) -> None:
    # Two processes reuse execution ids and have unrelated clocks.
    one, two = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    _write(one, resource={"host.name": "a", "process.pid": 1})
    _write(two, resource={"host.name": "b", "process.pid": 2})
    mixed = [*read_records(one), *read_records(two)]
    mixed.sort(key=lambda record: record.timestamp_monotonic_ns or 0)  # interleaved

    incidents = find_incidents(mixed)
    assert len(incidents) == 4
    for incident in incidents:
        hosts = {record.resource["host.name"] for record in incident.records}  # type: ignore[index]
        assert len(hosts) == 1


def test_summarize_counts_and_lists_failures(log_file: Path) -> None:
    summary = summarize(read_records(log_file), top=3)

    assert summary["records"] == 13
    assert summary["levels"] == {"DEBUG": 3, "INFO": 6, "ERROR": 4}
    assert summary["error_codes"] == {"GATEWAY_TIMEOUT": 2}
    assert summary["trees"] == 3
    assert summary["events"][0] == ["cart.loaded", 3]
    assert len(summary["events"]) == 3
    assert [entry["root"] for entry in summary["failed"]] == ["id-3", "id-5"]
    assert summary["failed"][0] == {
        "root": "id-3",
        "event": "charge",  # the first failure in the tree ...
        "error_code": "GATEWAY_TIMEOUT",  # ... and the code a later record gave it
        "timestamp": "2026-01-01T00:00:00+00:00",
        "errors": 2,
        "records": 4,
    }
    assert summarize([])["failed"] == []


# -- command line ----------------------------------------------------------


def test_cli_summary(log_file: Path) -> None:
    status, out = _run("summary", str(log_file))
    assert status == 0
    assert "records   13" in out
    assert "levels    DEBUG=3  INFO=6  ERROR=4" in out
    assert "codes     GATEWAY_TIMEOUT=2" in out
    assert "failed executions: 2" in out

    status, out = _run("summary", "--json", str(log_file))
    assert status == 0
    assert json.loads(out)["records"] == 13


def test_cli_incidents_lists_writes_and_prints(log_file: Path, tmp_path: Path) -> None:
    status, out = _run("incidents", str(log_file))
    assert status == 0
    assert "incident-000001" in out and "charge:TimeoutError" in out and "root=id-3" in out
    assert out.strip().endswith("2 incident(s)")

    target = tmp_path / "incidents"
    status, out = _run("incidents", str(log_file), "-o", str(target), "--indent", "2")
    assert status == 0
    assert f"2 incident(s), written to {target}" in out
    assert sorted(path.name for path in target.iterdir()) == [
        "incident-000001.json",
        "incident-000002.json",
    ]
    document = json.loads((target / "incident-000001.json").read_text(encoding="utf-8"))
    assert document["final"] is True and document["root"] == "id-3"

    status, out = _run("incidents", "--json", str(log_file))  # one document per line
    assert [json.loads(line)["incident_id"] for line in out.splitlines()] == [
        "incident-000001",
        "incident-000002",
    ]


def test_cli_incidents_writing_never_prunes_an_existing_directory(
    log_file: Path, tmp_path: Path
) -> None:
    target = tmp_path / "incidents"
    target.mkdir()
    (target / "from-an-earlier-run.json").write_text("{}", encoding="utf-8")

    _run("incidents", str(log_file), "-o", str(target))
    assert (target / "from-an-earlier-run.json").exists()
    assert len(list(target.iterdir())) == 3


def test_cli_incidents_options(log_file: Path) -> None:
    _, out = _run("incidents", "--slower-than", "0.05", str(log_file))
    assert out.strip().endswith("3 incident(s)")  # slow operations count as failures too

    _, out = _run("incidents", "--trigger", "CRITICAL", str(log_file))
    assert out.strip() == "0 incident(s)"

    _, out = _run("incidents", "--max-records", "1", str(log_file))
    assert "records=1" in out and "truncated=" in out


def test_cli_reads_standard_input(log_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(log_file.read_text(encoding="utf-8")))
    status, out = _run("incidents")  # no FILE: standard input
    assert status == 0 and out.strip().endswith("2 incident(s)")

    monkeypatch.setattr(sys, "stdin", io.StringIO(log_file.read_text(encoding="utf-8")))
    status, out = _run("validate", "-")
    assert status == 0 and out == "13 valid record(s), 0 invalid line(s)\n"


def test_cli_incident_for_one_execution(log_file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    status, out = _run("incident", str(log_file), "-e", "id-4")  # a nested execution id
    assert status == 0
    document = json.loads(out)
    assert document["root"] == "id-3"
    assert document["fingerprint"] == "requested"
    assert document["trigger"] is None

    status, out = _run("incident", str(log_file), "--execution", "nope")
    assert status == 1 and out == ""
    assert "no records for execution 'nope'" in capsys.readouterr().err


def test_cli_validate_reports_bad_lines(tmp_path: Path, log_file: Path) -> None:
    good = log_file.read_text(encoding="utf-8").splitlines()[0]
    damaged = json.loads(good)
    damaged["severity_number"] = "nine"
    path = tmp_path / "mixed.jsonl"
    path.write_text(f"{good}\nnot json\n\n{json.dumps(damaged)}\n", encoding="utf-8")

    status, out = _run("validate", str(path))
    assert status == 1
    assert f"{path}:2: not a JSON object" in out
    assert f"{path}:4: field 'severity_number' must be an integer, got str" in out
    assert out.strip().endswith("1 valid record(s), 2 invalid line(s)")


def test_cli_validate_stops_listing_after_many_errors(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text("nope\n" * 60, encoding="utf-8")
    status, out = _run("validate", str(path))
    assert status == 1
    assert out.count(": not a JSON object") == 50
    assert "... and 10 more invalid line(s)" in out


def test_cli_strict_and_missing_files(
    tmp_path: Path, log_file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    noisy = tmp_path / "noisy.jsonl"
    noisy.write_text("plain text line\n" + log_file.read_text(encoding="utf-8"), encoding="utf-8")

    status, out = _run("summary", str(noisy))  # lenient by default: logs are shared
    assert status == 0 and "records   13" in out
    status, _ = _run("summary", "--strict", str(noisy))
    assert status == 2
    assert "noisy.jsonl:1: not a JSON object" in capsys.readouterr().err

    status, _ = _run("summary", str(tmp_path / "missing.jsonl"))
    assert status == 2
    assert capsys.readouterr().err.startswith("obslog: ")


def test_cli_version_and_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as version:
        cli.main(["--version"])
    assert version.value.code == 0
    assert capsys.readouterr().out.strip() == f"obslog {obslog.__version__}"

    with pytest.raises(SystemExit) as usage:
        cli.main([])  # a command is required
    assert usage.value.code == 2


def test_python_m_obslog(log_file: Path) -> None:
    source = str(Path(obslog.__file__).resolve().parents[1])
    env = dict(os.environ, PYTHONPATH=source)
    run = subprocess.run(
        [sys.executable, "-m", "obslog", "validate", str(log_file)],
        capture_output=True,
        text=True,
        env=env,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "13 valid record(s), 0 invalid line(s)"


def test_find_incidents_withholds_nothing() -> None:
    # A live recorder would de-duplicate these: same fingerprint, the same instant.
    memory = MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[memory], clock=FrozenClock()).get_logger("m")
    for n in range(3):
        with obslog.context(execution_id=f"req-{n}"):
            log.error("db.failed", error_code="DB_TIMEOUT")

    assert len(find_incidents(memory.records)) == 3
