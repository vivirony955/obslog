"""Built-in sinks (PRODUCT.md §7, FR-002, FR-005, EXT-002).

``Stream`` (stdout/stderr), ``Memory`` (testing), ``Null``, ``Multi`` (fan-out),
``Pipeline`` (runs processors before a downstream sink), and ``Batching`` (buffers and
flushes downstream in batches, for high-volume delivery). The ``Sink`` contract itself
is a protocol in :mod:`obslog.api.protocols`.
"""

from __future__ import annotations

from obslog.sinks.batching import Batching
from obslog.sinks.memory import Memory
from obslog.sinks.multi import Multi
from obslog.sinks.null import Null
from obslog.sinks.pipeline import Pipeline
from obslog.sinks.stream import Stream

__all__ = ["Batching", "Memory", "Multi", "Null", "Pipeline", "Stream"]
