"""M2 configuration tests (PRODUCT.md §12, CFG-001..008)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import obslog
from obslog.config.env import env_mapping
from obslog.config.loaders import load_file, resolve
from obslog.config.schema import Config, resolve_components
from obslog.diagnostics import FlightRecorder
from obslog.sinks import File

# -- schema validation -----------------------------------------------------


def test_config_defaults() -> None:
    cfg = Config.from_mapping({})
    assert cfg.level == "INFO"
    assert cfg.format == "auto"
    assert cfg.sink == "stderr"
    assert cfg.sample_rate == 1.0


def test_config_rejects_unknown_key() -> None:
    with pytest.raises(ValueError, match="unknown config keys"):
        Config.from_mapping({"levle": "INFO"})


def test_config_rejects_bad_level_format_and_sink() -> None:
    with pytest.raises(ValueError, match="unknown level"):
        Config.from_mapping({"level": "LOUD"})
    with pytest.raises(ValueError, match="invalid format"):
        Config.from_mapping({"format": "xml"})
    with pytest.raises(ValueError, match="invalid sink"):
        Config.from_mapping({"sink": "syslog"})


def test_config_rejects_redact_string_and_bad_sample_rate() -> None:
    with pytest.raises(ValueError, match="redact must be a list"):
        Config.from_mapping({"redact": "password"})
    with pytest.raises(ValueError, match="sample_rate must be a number"):
        Config.from_mapping({"sample_rate": "fast"})


def test_resolve_components_builds_processors_from_config() -> None:
    cfg = Config.from_mapping({"redact": ["password"], "sample_rate": 0.5})
    resolved = resolve_components(cfg)
    assert resolved.processors is not None
    assert len(resolved.processors) == 2  # Redact + Sample
    assert len(resolved.sinks) == 1


def test_resolve_components_no_processors_when_defaults() -> None:
    assert resolve_components(Config.from_mapping({})).processors is None


# -- environment -----------------------------------------------------------


def test_env_mapping_parses_all_supported_vars() -> None:
    env = {
        "OBSLOG_LEVEL": "DEBUG",
        "OBSLOG_FORMAT": "json",
        "OBSLOG_SINK": "stdout",
        "OBSLOG_REDACT": "password, token ,",
        "OBSLOG_SAMPLE_RATE": "0.25",
        "OBSLOG_SERVICE_NAME": "svc",
        "OBSLOG_ENV": "prod",
    }
    mapping = env_mapping(env)
    assert mapping["level"] == "DEBUG"
    assert mapping["redact"] == ("password", "token")
    assert mapping["sample_rate"] == 0.25
    assert mapping["resource"] == {"service.name": "svc", "deployment.environment": "prod"}


def test_env_mapping_rejects_bad_sample_rate() -> None:
    with pytest.raises(ValueError, match="OBSLOG_SAMPLE_RATE"):
        env_mapping({"OBSLOG_SAMPLE_RATE": "fast"})


# -- file loading & precedence ---------------------------------------------


def test_load_file_json(tmp_path: Path) -> None:
    path = tmp_path / "obslog.json"
    path.write_text(json.dumps({"level": "WARNING"}), encoding="utf-8")
    assert load_file(path) == {"level": "WARNING"}


def test_load_file_yaml_or_reports_missing_extra(tmp_path: Path) -> None:
    path = tmp_path / "obslog.yaml"
    path.write_text("level: WARNING\n", encoding="utf-8")
    try:
        import yaml  # noqa: F401
    except ImportError:
        with pytest.raises(ImportError, match=r"obslog-sdk\[yaml\]"):
            load_file(path)
    else:
        assert load_file(path) == {"level": "WARNING"}


def test_load_file_rejects_unknown_suffix(tmp_path: Path) -> None:
    path = tmp_path / "obslog.txt"
    path.write_text("level: INFO", encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported config file type"):
        load_file(path)


def test_load_file_rejects_non_mapping(tmp_path: Path) -> None:
    path = tmp_path / "obslog.json"
    path.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    with pytest.raises(ValueError, match="must contain a mapping"):
        load_file(path)


def test_resolve_precedence_env_over_file_and_overrides_over_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "obslog.json"
    path.write_text(json.dumps({"level": "WARNING", "format": "console"}), encoding="utf-8")
    monkeypatch.setenv("OBSLOG_LEVEL", "ERROR")  # env beats file
    cfg = resolve(file=path, use_env=True, overrides={"format": "json"})  # override beats env
    assert cfg.level == "ERROR"
    assert cfg.format == "json"


# -- end-to-end wiring -----------------------------------------------------


def test_configure_from_mapping_applies_redaction(capsys: pytest.CaptureFixture[str]) -> None:
    obslog.configure_from_mapping({"level": "INFO", "redact": ["password"]})
    obslog.get_logger("t").info("login", password="hunter2", user="alice")
    err = capsys.readouterr().err
    assert "hunter2" not in err
    assert "***" in err
    assert "alice" in err


def test_configure_from_env_applies_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OBSLOG_LEVEL", "ERROR")
    provider = obslog.configure_from_env()
    assert provider.is_enabled(obslog.Level.ERROR)
    assert not provider.is_enabled(obslog.Level.INFO)


def test_configure_from_file_json(tmp_path: Path) -> None:
    path = tmp_path / "obslog.json"
    path.write_text(json.dumps({"level": "DEBUG"}), encoding="utf-8")
    provider = obslog.configure_from_file(str(path))
    assert provider.is_enabled(obslog.Level.DEBUG)


# -- flight recorder (CFG-009) ---------------------------------------------


def test_capture_level_and_incident_dir_switch_the_recorder_on(tmp_path: Path) -> None:
    cfg = Config.from_mapping(
        {"level": "INFO", "capture_level": "debug", "incident_dir": tmp_path / "incidents"}
    )
    assert cfg.capture_level == "debug"
    assert cfg.incident_dir == str(tmp_path / "incidents")

    resolved = resolve_components(cfg)
    # The provider builds from the capture level; the recorder ships from ``level``.
    assert resolved.level == "debug"
    assert isinstance(resolved.sinks[0], FlightRecorder)


def test_incident_dir_alone_keeps_the_provider_level() -> None:
    resolved = resolve_components(Config.from_mapping({"incident_dir": "incidents"}))
    assert resolved.level == "INFO"
    assert isinstance(resolved.sinks[0], FlightRecorder)


def test_no_recorder_unless_asked_for() -> None:
    [sink] = resolve_components(Config.from_mapping({})).sinks
    assert not isinstance(sink, FlightRecorder)


def test_recorder_config_is_validated() -> None:
    with pytest.raises(ValueError, match="capture_level 'WARNING' must not be above level"):
        Config.from_mapping({"level": "INFO", "capture_level": "WARNING"})
    with pytest.raises(ValueError, match="unknown level"):
        Config.from_mapping({"capture_level": "LOUD"})
    with pytest.raises(ValueError, match="incident_dir must be a non-empty path"):
        Config.from_mapping({"incident_dir": ""})
    with pytest.raises(ValueError, match="incident_dir must be a non-empty path"):
        Config.from_mapping({"incident_dir": 7})
    with pytest.raises(ValueError, match="sample_rate cannot be combined"):
        Config.from_mapping({"capture_level": "DEBUG", "sample_rate": 0.5})


def test_env_mapping_parses_recorder_vars() -> None:
    mapping = env_mapping({"OBSLOG_CAPTURE_LEVEL": "DEBUG", "OBSLOG_INCIDENT_DIR": "/var/x"})
    assert mapping == {"capture_level": "DEBUG", "incident_dir": "/var/x"}


def test_configured_recorder_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    obslog.configure_from_mapping(
        {
            "level": "INFO",
            "capture_level": "DEBUG",
            "incident_dir": str(tmp_path),
            "format": "json",
            "redact": ["card"],
        }
    )
    log = obslog.get_logger("app")
    with obslog.context(execution_id="healthy"):
        log.debug("healthy.detail")
    with obslog.context(execution_id="failing"):
        log.debug("gateway.call", card="4111-1111")
        log.error("charge.failed", error_code="GW_TIMEOUT")

    # The stream carries detail for the failing execution only, already redacted.
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert [line["event"] for line in lines] == ["gateway.call", "charge.failed"]
    assert lines[0]["metadata"] == {"card": "***"}

    [path] = tmp_path.glob("*.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["fingerprint"] == "charge.failed:GW_TIMEOUT"
    assert [record["event"] for record in document["records"]] == ["gateway.call", "charge.failed"]
    # The whole secret: a bare "4111" can occur by chance in the document's hex digests.
    assert "4111-1111" not in path.read_text(encoding="utf-8")


# -- file sink, redaction and caller options (CFG-010) ---------------------


def test_file_sink_from_config(tmp_path: Path) -> None:
    path = tmp_path / "logs" / "app.jsonl"
    cfg = Config.from_mapping({"sink": "file", "path": path, "max_bytes": "1000", "backups": 2})
    assert (cfg.sink, cfg.path, cfg.max_bytes, cfg.backups) == ("file", str(path), 1000, 2)

    [sink] = resolve_components(cfg).sinks
    assert isinstance(sink, File)
    assert sink.path == path
    sink.close()


def test_file_sink_config_is_validated() -> None:
    with pytest.raises(ValueError, match="sink 'file' needs a path"):
        Config.from_mapping({"sink": "file"})
    with pytest.raises(ValueError, match="path is only used with sink 'file'"):
        Config.from_mapping({"path": "app.jsonl"})
    with pytest.raises(ValueError, match="path must be a non-empty path"):
        Config.from_mapping({"sink": "file", "path": ""})
    for bad in (-1, "many", True, 1.5):
        with pytest.raises(ValueError, match="max_bytes must be a whole number >= 0"):
            Config.from_mapping({"max_bytes": bad})
    with pytest.raises(ValueError, match="backups must be a whole number >= 0"):
        Config.from_mapping({"backups": "-2"})


def test_flags_accept_booleans_and_the_usual_words() -> None:
    assert Config.from_mapping({"redact_secrets": True}).redact_secrets is True
    assert Config.from_mapping({"redact_secrets": "yes"}).redact_secrets is True
    assert Config.from_mapping({"capture_caller": "ON"}).capture_caller is True
    assert Config.from_mapping({"capture_caller": "0"}).capture_caller is False
    assert Config.from_mapping({}).capture_caller is False
    with pytest.raises(ValueError, match="capture_caller must be true or false"):
        Config.from_mapping({"capture_caller": "maybe"})


def test_redact_secrets_installs_a_redactor_even_without_keys() -> None:
    resolved = resolve_components(Config.from_mapping({"redact_secrets": True}))
    assert resolved.processors is not None
    assert len(resolved.processors) == 1


def test_env_mapping_passes_the_file_and_flag_variables() -> None:
    mapping = env_mapping(
        {
            "OBSLOG_SINK": "file",
            "OBSLOG_PATH": "/var/log/app.jsonl",
            "OBSLOG_MAX_BYTES": "1048576",
            "OBSLOG_BACKUPS": "3",
            "OBSLOG_REDACT_SECRETS": "true",
            "OBSLOG_CAPTURE_CALLER": "1",
        }
    )
    cfg = Config.from_mapping(mapping)
    assert (cfg.path, cfg.max_bytes, cfg.backups) == ("/var/log/app.jsonl", 1048576, 3)
    assert (cfg.redact_secrets, cfg.capture_caller) == (True, True)


def test_configured_file_sink_end_to_end(tmp_path: Path) -> None:
    path = tmp_path / "app.jsonl"
    provider = obslog.configure_from_mapping(
        {"sink": "file", "path": str(path), "redact_secrets": True, "capture_caller": True}
    )
    assert provider.capture_caller is True
    obslog.get_logger("app").info("call.made", header="Bearer abcdefgh12345678")
    obslog.shutdown()  # closes the file

    [line] = path.read_text(encoding="utf-8").splitlines()
    stored = json.loads(line)
    assert stored["metadata"] == {"header": "***"}
    assert stored["caller"]["function"].endswith("test_configured_file_sink_end_to_end")


def test_incident_delivery_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OBSLOG_INCIDENT_DELIVERY", "background")
    monkeypatch.setenv("OBSLOG_CAPTURE_LEVEL", "DEBUG")
    provider = obslog.configure_from_env()
    [recorder] = provider._sinks
    assert getattr(recorder, "_background", False) is True

    with pytest.raises(ValueError, match="incident_delivery"):
        obslog.configure_from_mapping({"incident_delivery": "eventually"})
