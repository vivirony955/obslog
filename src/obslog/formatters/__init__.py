"""Formatters (PRODUCT.md §7, SCHEMA-005, DIAG-004).

Public namespace, also exposed as ``obslog.formats``. Use the factory functions
``json()`` and ``console()`` (matching the API examples in PRODUCT.md §10), or the
classes directly. Formatters serialize a ``Record`` at the edge of a sink and must be
deterministic.
"""

from __future__ import annotations

from obslog.formatters._console import ConsoleFormatter
from obslog.formatters._json import JsonFormatter

__all__ = ["ConsoleFormatter", "JsonFormatter", "console", "json"]


def json(*, sort_keys: bool = True, ensure_ascii: bool = False) -> JsonFormatter:
    """Return a deterministic JSON formatter (``obslog.formats.json()``)."""
    return JsonFormatter(sort_keys=sort_keys, ensure_ascii=ensure_ascii)


def console() -> ConsoleFormatter:
    """Return a human-readable console formatter (``obslog.formats.console()``)."""
    return ConsoleFormatter()
