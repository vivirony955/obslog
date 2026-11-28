"""The evidence benchmark as a regression test (PRODUCT.md DIAG-015).

``evals/evidence.py`` injects faults whose cause is visible only in a DEBUG record. If
an incident ever stops containing that record, or stops being small, the product has
stopped doing the one thing it is for — so the benchmark's result is asserted here.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "evals" / "evidence.py"


@pytest.fixture(scope="module")
def evidence() -> ModuleType:
    spec = importlib.util.spec_from_file_location("obslog_evals_evidence", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


def test_the_cause_is_in_every_incident_and_never_in_info_logs(evidence: ModuleType) -> None:
    report = evidence.run()

    assert report["scenarios"] == len(evidence.SCENARIOS) == 8
    for row in report["rows"]:
        name = row["scenario"]
        assert row["incident"]["cause_present"], name
        assert row["DEBUG logs"]["cause_present"], name
        assert not row["INFO logs"]["cause_present"], name  # what makes the fault hard
        # Everything in the incident is about the failed execution, and it is a small
        # fraction of the DEBUG log it replaces.
        assert row["incident"]["signal"] == 1.0, name
        assert row["incident"]["bytes"] * 20 < row["DEBUG logs"]["bytes"], name
        assert row["incident"]["bytes"] * 5 < row["INFO logs"]["bytes"], name
        # The baseline points at the cause, among very few fields (DIAG-019).
        assert row["incident"]["cause_flagged"], name
        assert row["incident"]["flagged"] <= 2, name


def test_the_benchmark_is_deterministic(evidence: ModuleType) -> None:
    assert evidence.run() == evidence.run()
    scenario = evidence.SCENARIOS[0]
    first, second = evidence.collect(scenario), evidence.collect(scenario)
    assert first["incident"]["text"] == second["incident"]["text"]  # byte for byte


def test_the_table_and_the_json_report(
    evidence: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert evidence.main([]) == 0
    table = capsys.readouterr().out
    assert "cause in the evidence" in table and "8/8" in table and "0/8" in table

    assert evidence.main(["--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["totals"]["incident"]["cause_present"] == 8
    assert "text" not in report["rows"][0]["incident"]  # measurements, not the evidence


def test_an_agent_command_can_be_plugged_in(evidence: ModuleType) -> None:
    # A stand-in for a model: it repeats what it was given, so it "finds" a cause
    # exactly when the evidence names it. Enough to check the plumbing and the scoring.
    echo = f'"{sys.executable}" -c "import sys; sys.stdout.write(sys.stdin.read())"'
    report = evidence.run(agent=echo)

    assert report["totals"]["incident"]["agent_found_cause"] == 8
    assert report["totals"]["DEBUG logs"]["agent_found_cause"] == 8
    assert report["totals"]["INFO logs"]["agent_found_cause"] == 0
    assert "agent named the cause" in evidence.render_table(report)
