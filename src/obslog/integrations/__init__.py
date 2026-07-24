"""Framework and ecosystem integrations (PRODUCT.md §14, EXT-005).

Dependency-free integrations are re-exported here:

- ``LoggingSink`` / ``ObslogHandler`` — the stdlib ``logging`` bridge.
- ``ASGICorrelationMiddleware`` — per-request correlation for any ASGI app.

The OpenTelemetry integration requires the ``otel`` extra and is imported explicitly::

    from obslog.integrations.opentelemetry import OTelExporter, record_to_otel
"""

from __future__ import annotations

from obslog.integrations.asgi import ASGICorrelationMiddleware
from obslog.integrations.stdlib import LoggingSink, ObslogHandler

__all__ = ["ASGICorrelationMiddleware", "LoggingSink", "ObslogHandler"]
