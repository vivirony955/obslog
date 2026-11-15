"""File sink tests (PRODUCT.md FR-008): JSON lines on disk, bounded by rotation."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import obslog
from obslog.sinks import Batching, File
from obslog.testing import FrozenClock


def _logger(sink: object) -> obslog.Logger:
    # A frozen clock and an empty resource make every line the same size.
    provider = obslog.Telemetry(level="TRACE", sinks=[sink], clock=FrozenClock(), resource={})  # type: ignore[list-item]
    return provider.get_logger("m")


def _numbers(path: Path) -> list[int]:
    lines = path.read_bytes().split(b"\n")
    assert lines[-1] == b""  # every record ends with a newline
    return [json.loads(line)["metadata"]["n"] for line in lines[:-1]]


def test_file_sink_appends_json_lines(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "app.jsonl"  # the parent directory is created
    sink = File(path)
    log = _logger(sink)
    for n in range(3):
        log.info("e", n=n)

    assert sink.path == path
    assert _numbers(path) == [0, 1, 2]  # durable before the sink is closed
    assert b"\r" not in path.read_bytes()  # "\n" on every platform
    sink.close()

    again = File(path)  # a restart appends; it does not truncate
    _logger(again).info("e", n=3)
    again.close()
    assert _numbers(path) == [0, 1, 2, 3]


def test_file_sink_reopens_after_close(tmp_path: Path) -> None:
    sink = File(tmp_path / "app.jsonl")
    log = _logger(sink)
    log.info("e", n=1)
    sink.close()
    sink.flush()  # closed: nothing to flush
    log.info("e", n=2)
    sink.close()

    assert _numbers(sink.path) == [1, 2]


def test_file_sink_rotates_by_size_and_keeps_only_its_backups(tmp_path: Path) -> None:
    path = tmp_path / "app.jsonl"
    probe = File(tmp_path / "probe.jsonl")
    _logger(probe).info("e", n=10)
    probe.close()
    line = probe.path.stat().st_size
    probe.path.unlink()

    sink = File(path, max_bytes=2 * line + 1, backups=2)  # room for two records
    log = _logger(sink)
    for n in range(10, 22):
        log.info("e", n=n)
    sink.close()

    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "app.jsonl",
        "app.jsonl.1",
        "app.jsonl.2",
    ]
    assert _numbers(path) == [20, 21]  # the newest records are in the live file
    assert _numbers(tmp_path / "app.jsonl.1") == [18, 19]
    assert _numbers(tmp_path / "app.jsonl.2") == [16, 17]  # anything older is gone
    assert all(p.stat().st_size <= 2 * line + 1 for p in tmp_path.iterdir())


def test_file_sink_with_no_backups_starts_over(tmp_path: Path) -> None:
    path = tmp_path / "app.jsonl"
    sink = File(path, max_bytes=1, backups=0)  # one record per file, nothing kept
    log = _logger(sink)
    for n in range(4):
        log.info("e", n=n)
    sink.close()

    assert [p.name for p in tmp_path.iterdir()] == ["app.jsonl"]
    assert _numbers(path) == [3]


def test_file_sink_writes_a_batch_in_one_go(tmp_path: Path) -> None:
    sink = File(tmp_path / "app.jsonl")
    with Batching(sink, max_batch=3) as batching:
        log = _logger(batching)
        log.info("e", n=1)
        log.info("e", n=2)
        assert sink.path.stat().st_size == 0  # still buffered
        log.info("e", n=3)
        assert _numbers(sink.path) == [1, 2, 3]
    sink.close()


def test_file_sink_keeps_writing_after_a_failed_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = File(tmp_path / "app.jsonl", max_bytes=1, backups=1)
    log = _logger(sink)
    log.info("e", n=1)

    def refuse(*args: object) -> None:
        raise PermissionError("the old file is locked")

    monkeypatch.setattr(os, "replace", refuse)
    log.info("e", n=2)  # rotation fails; the provider isolates it and reports it
    monkeypatch.undo()
    log.info("e", n=3)  # ... and delivery carries on
    sink.close()

    kept = _numbers(sink.path) + _numbers(tmp_path / "app.jsonl.1")
    assert 3 in kept


def test_file_sink_fails_at_construction_when_it_cannot_write(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        File(tmp_path)  # a directory, not a file
    with pytest.raises(ValueError, match="max_bytes"):
        File(tmp_path / "a.jsonl", max_bytes=-1)
    with pytest.raises(ValueError, match="backups"):
        File(tmp_path / "a.jsonl", backups=-1)


def test_file_sink_accepts_another_formatter(tmp_path: Path) -> None:
    sink = File(tmp_path / "app.log", format=obslog.formats.console())
    _logger(sink).info("order.completed", n=1)
    sink.close()

    assert "order.completed" in sink.path.read_text(encoding="utf-8")
    assert not sink.path.read_text(encoding="utf-8").startswith("{")
