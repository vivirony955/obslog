"""M5 plugin-discovery tests (PRODUCT.md EXT-004)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from obslog import plugins


@dataclass
class _FakeEntryPoint:
    name: str
    value: object

    def load(self) -> object:
        return self.value


def test_discover_loads_entry_points(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = object()

    def fake_entry_points(*, group: str) -> list[_FakeEntryPoint]:
        assert group == "obslog.sinks"
        return [_FakeEntryPoint("thing", sentinel)]

    monkeypatch.setattr(plugins, "entry_points", fake_entry_points)
    assert plugins.discover("obslog.sinks") == {"thing": sentinel}


def test_registry_register_get_and_names() -> None:
    registry = plugins.Registry()
    factory = object()
    registry.register("stream", factory)
    assert registry.get("stream") is factory
    assert "stream" in registry
    assert "nope" not in registry
    assert registry.names() == ("stream",)


def test_registry_load_entry_points_merges(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugins, "discover", lambda group: {"a": 1, "b": 2})
    registry = plugins.Registry(group="obslog.processors")
    registry.load_entry_points()
    assert registry.get("a") == 1
    assert registry.names() == ("a", "b")


def test_registry_requires_group() -> None:
    with pytest.raises(ValueError, match="no entry-point group"):
        plugins.Registry().load_entry_points()
