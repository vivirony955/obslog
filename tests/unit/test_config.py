"""M2 configuration tests (PRODUCT.md §12, CFG-001..008)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import obslog
from obslog.config.env import env_mapping
from obslog.config.loaders import load_file, resolve
from obslog.config.schema import Config, resolve_components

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
        with pytest.raises(ImportError, match=r"obslog\[yaml\]"):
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
