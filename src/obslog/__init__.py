"""obslog — AI-native, domain-agnostic observability SDK for Python.

The authoritative specification is ``PRODUCT.md`` at the repository root; the
architecture is recorded in ``docs/adr/ADR-0001-architecture.md``. Per API-017, only
the symbols re-exported here and the documented submodules (``obslog.sinks``,
``obslog.formats``, ``obslog.processors``, ``obslog.testing``) are public API.

Quickstart::

    import obslog

    log = obslog.get_logger(__name__)
    log.info("order.completed", order_id=7, duration_ms=12)
"""

from __future__ import annotations

from obslog import diagnostics as diagnostics
from obslog import formatters as formats
from obslog import integrations as integrations
from obslog import plugins as plugins
from obslog import processors as processors
from obslog import sinks as sinks
from obslog import testing as testing
from obslog.api.levels import Level
from obslog.api.logger import Logger
from obslog.core.context import context
from obslog.core.lazy import Lazy, lazy
from obslog.core.provider import (
    Telemetry,
    configure,
    configure_from_env,
    configure_from_file,
    configure_from_mapping,
    get_logger,
    new_id,
)

__all__ = [
    "Lazy",
    "Level",
    "Logger",
    "Telemetry",
    "__version__",
    "configure",
    "configure_from_env",
    "configure_from_file",
    "configure_from_mapping",
    "context",
    "diagnostics",
    "formats",
    "get_logger",
    "integrations",
    "lazy",
    "new_id",
    "plugins",
    "processors",
    "sinks",
    "testing",
]

__version__ = "0.1.0"
