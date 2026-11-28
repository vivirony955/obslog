"""obslog — evidence for the failures you need to explain.

A domain-agnostic structured-logging SDK for Python with a flight recorder inside: the
detailed records of each unit of work are kept in bounded memory and, when one fails,
released to the log stream together with one self-contained incident document. The SDK
has no runtime dependencies and never calls a model.

The authoritative specification is ``PRODUCT.md`` at the repository root; the
architecture is recorded in ``docs/adr/``. Per API-017, only the symbols re-exported
here and the documented submodules (``obslog.sinks``, ``obslog.formats``,
``obslog.processors``, ``obslog.diagnostics``, ``obslog.testing``,
``obslog.integrations``, ``obslog.plugins``) are public API.

Quickstart::

    import obslog

    log = obslog.get_logger(__name__)
    with log.operation("handle_order", order_id=7):
        log.info("order.completed", duration_ms=12)

The command line for stored records is ``python -m obslog``.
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
from obslog.core.context import context, propagate
from obslog.core.hooks import install_hooks
from obslog.core.lazy import Lazy, lazy
from obslog.core.provider import (
    Telemetry,
    configure,
    configure_from_env,
    configure_from_file,
    configure_from_mapping,
    flush,
    get_logger,
    new_id,
    shutdown,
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
    "flush",
    "formats",
    "get_logger",
    "install_hooks",
    "integrations",
    "lazy",
    "new_id",
    "plugins",
    "processors",
    "propagate",
    "shutdown",
    "sinks",
    "testing",
]

__version__ = "0.1.0"
