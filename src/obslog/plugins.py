"""Plugin discovery and registration (PRODUCT.md §14, EXT-004).

Plugins (sinks, processors, exporters, context extractors) are discovered via Python
entry points and/or registered explicitly. Standard groups:

- ``obslog.sinks``
- ``obslog.processors``
- ``obslog.exporters``
- ``obslog.plugins`` (general)

A :class:`Registry` maps names to factories so configuration and application code can
reference plugins by name without importing them directly.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any, cast


def discover(group: str) -> dict[str, object]:
    """Load all entry points in ``group`` into a ``{name: object}`` mapping."""
    try:
        selected = entry_points(group=group)  # Python 3.10+
    except TypeError:  # pragma: no cover - Python 3.9 fallback
        selected = cast("Any", entry_points()).get(group, [])
    return {ep.name: ep.load() for ep in selected}


class Registry:
    """A named registry of plugin factories, seedable from entry points."""

    def __init__(self, *, group: str | None = None) -> None:
        self._group = group
        self._items: dict[str, object] = {}

    def register(self, name: str, factory: object) -> None:
        """Register ``factory`` under ``name`` (overwriting any existing entry)."""
        self._items[name] = factory

    def get(self, name: str) -> object | None:
        """Return the factory registered under ``name``, or ``None``."""
        return self._items.get(name)

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str) and name in self._items

    def names(self) -> tuple[str, ...]:
        """Return the registered names, sorted."""
        return tuple(sorted(self._items))

    def load_entry_points(self, group: str | None = None) -> None:
        """Merge entry points from ``group`` (or the registry's default group)."""
        target = group or self._group
        if target is None:
            raise ValueError("no entry-point group specified")
        self._items.update(discover(target))
