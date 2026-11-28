"""Last-good baselines and incident integrity (PRODUCT.md DIAG-019, DIAG-020)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import obslog
from obslog.cli import main
from obslog.diagnostics import FlightRecorder, Incident, IncidentDirectory, verify_incident
from obslog.diagnostics.baseline import Baselines
from obslog.testing import FrozenClock, SequentialIds

SECOND = 1_000_000_000


def _rig(**options: object) -> tuple[obslog.Logger, list[Incident], FrozenClock]:
    deliveries: list[Incident] = []
    clock = FrozenClock()
    recorder = FlightRecorder(on_incident=deliveries.append, **options)  # type: ignore[arg-type]
    provider = obslog.Telemetry(
        level="TRACE", sinks=[recorder], clock=clock, id_generator=SequentialIds()
    )
    return provider.get_logger("svc"), deliveries, clock


def _request(log: obslog.Logger, n: int, *, map_version: int = 7, fail: bool = False) -> None:
    with log.operation("handle_request", request=n):
        log.debug("router.shard_selected", shard=n % 8, map_version=map_version, region="eu")
        if fail:
            raise LookupError("cart not found")
        log.debug("cart.loaded", items=3)


def _finals(deliveries: list[Incident]) -> list[Incident]:
    return [incident for incident in deliveries if incident.final]


# -- baselines ---------------------------------------------------------------------


def test_an_incident_names_the_value_that_differs_from_successful_runs() -> None:
    log, deliveries, clock = _rig()
    for n in range(5):
        _request(log, n)
        clock.advance(monotonic_ns=2 * SECOND)  # past baseline_interval: each is learned
    with pytest.raises(LookupError):
        _request(log, 99, map_version=6, fail=True)

    [incident] = _finals(deliveries)
    baseline = incident.to_dict()["baseline"]
    assert baseline["operation"] == "handle_request"  # type: ignore[index]
    assert baseline["runs"] == 5  # type: ignore[index]
    # map_version was 7 every time it worked; "shard" and "request" vary, so are ignored.
    assert baseline["changed"] == [  # type: ignore[index]
        {
            "event": "router.shard_selected",
            "field": "map_version",
            "baseline": 7,
            "value": 6,
            "record": 0,
        }
    ]
    assert baseline["missing_steps"] == ["cart.loaded"]  # type: ignore[index]
    assert baseline["unexpected_steps"] == []  # type: ignore[index]


def test_learning_is_sampled_once_per_interval() -> None:
    log, deliveries, clock = _rig(baseline_interval=10.0)
    for n in range(20):
        _request(log, n)
        clock.advance(monotonic_ns=SECOND)
    with pytest.raises(LookupError):
        _request(log, 99, fail=True)
    baseline = _finals(deliveries)[0].to_dict()["baseline"]
    assert baseline["runs"] == 2  # type: ignore[index]  # at 0 s and 10 s, of 20 requests


def test_one_successful_run_is_not_enough_to_call_a_value_changed() -> None:
    log, deliveries, _ = _rig()
    _request(log, 1)
    with pytest.raises(LookupError):
        _request(log, 2, map_version=6, fail=True)
    baseline = _finals(deliveries)[0].to_dict()["baseline"]
    assert baseline["changed"] == []  # type: ignore[index]


def test_failed_runs_are_not_learned_from_and_baselines_can_be_off() -> None:
    log, deliveries, clock = _rig()
    for n in range(3):
        with pytest.raises(LookupError):
            _request(log, n, map_version=6, fail=True)
        clock.advance(monotonic_ns=2 * SECOND)
    assert all("baseline" not in incident.to_dict() for incident in deliveries)

    log, deliveries, clock = _rig(baseline=False)
    for n in range(3):
        _request(log, n)
        clock.advance(monotonic_ns=2 * SECOND)
    with pytest.raises(LookupError):
        _request(log, 9, fail=True)
    assert "baseline" not in _finals(deliveries)[0].to_dict()


def test_a_boolean_is_not_the_same_value_as_a_number() -> None:
    baselines = Baselines(0)
    for flag in (False, False):
        sink = obslog.testing.MemorySink()
        obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("x").debug("e", flag=flag)
        baselines.learn("op", sink.records, 0)
    sink = obslog.testing.MemorySink()
    obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("x").debug("e", flag=0)
    sketch = baselines.get("op")
    assert sketch is not None
    [changed] = sketch.compare(sink.records)["changed"]  # type: ignore[misc]
    assert (changed["baseline"], changed["value"]) == (False, 0)  # type: ignore[index]


def test_baselines_are_bounded() -> None:
    baselines = Baselines(0)
    sink = obslog.testing.MemorySink()
    log = obslog.Telemetry(level="TRACE", sinks=[sink]).get_logger("x")
    for n in range(300):
        log.debug(f"event.{n}", **{f"field_{k}": k for k in range(40)})
    for operation in range(300):
        baselines.learn(f"op-{operation}", sink.records, operation)
    assert baselines.get("op-0") is None  # least recently learned operations go first
    sketch = baselines.get("op-299")
    assert sketch is not None
    assert len(sketch.steps) <= 128 and len(sketch.values) <= 512


# -- integrity ----------------------------------------------------------------------


def _incident() -> Incident:
    log, deliveries, _ = _rig()
    with pytest.raises(LookupError):
        _request(log, 1, fail=True)
    return _finals(deliveries)[0]


def test_every_document_is_sealed_and_any_change_is_detected() -> None:
    document = json.loads(_incident().to_json())
    assert document["integrity"]["algorithm"] == "sha256"
    assert verify_incident(document) == "intact"

    document["records"][0]["metadata"]["map_version"] = 8
    assert verify_incident(document) == "mismatch"

    del document["integrity"]
    assert verify_incident(document) == "unsealed"


def test_a_keyed_seal_proves_origin_only_with_the_key() -> None:
    document = json.loads(_incident().to_json(key=b"s3cret", key_id="prod-2026"))
    assert document["integrity"]["key_id"] == "prod-2026"
    assert verify_incident(document, key=b"s3cret") == "verified"
    assert verify_incident(document) == "needs-key"
    assert verify_incident(document, key=b"guess") == "mismatch"

    # Re-sealing with a plain digest after an edit does not pass for the keyed seal.
    document["fingerprint"] = "something else"
    assert verify_incident(document, key=b"s3cret") == "mismatch"


def test_cli_verify(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    IncidentDirectory(tmp_path / "keyed", key=b"k1")(_incident())
    IncidentDirectory(tmp_path / "plain")(_incident())
    [keyed] = (tmp_path / "keyed").glob("*.json")
    [plain] = (tmp_path / "plain").glob("*.json")

    monkeypatch.setenv("INCIDENT_KEY", "k1")
    assert main(["verify", str(keyed), str(plain), "--key-env", "INCIDENT_KEY"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0].startswith("verified")
    assert out.splitlines()[1].startswith("intact")

    assert main(["verify", str(plain), "--key-env", "INCIDENT_KEY", "--require-key"]) == 1
    assert main(["verify", str(keyed), "--strict"]) == 1  # needs-key
    capsys.readouterr()

    tampered = tmp_path / "tampered.json"
    tampered.write_text(plain.read_text(encoding="utf-8").replace("cart", "kart"), "utf-8")
    assert main(["verify", str(tampered)]) == 1
    assert capsys.readouterr().out.startswith("mismatch")

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    assert main(["verify", str(broken)]) == 1
    assert main(["verify", str(plain), "--key-env", "UNSET_VARIABLE_XYZ"]) == 2


def test_a_configured_incident_key_seals_the_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OBSLOG_INCIDENT_DIR", str(tmp_path))
    monkeypatch.setenv("OBSLOG_INCIDENT_KEY", "from-the-vault")
    monkeypatch.setenv("OBSLOG_SINK", "stdout")
    obslog.configure_from_env()
    obslog.get_logger("app").error("boom")
    obslog.flush()
    [path] = tmp_path.glob("*.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert verify_incident(document, key=b"from-the-vault") == "verified"

    with pytest.raises(ValueError, match="incident_key"):
        obslog.configure_from_mapping({"incident_key": ""})
