"""Record processors (PRODUCT.md §7, FR-004, NFR-SEC-001..002).

Processors are an ordered, typed stage that runs inside a
:class:`~obslog.sinks.pipeline.Pipeline` sink, before the formatter/exporter. Each
implements the ``process(record) -> Record | None`` protocol; returning ``None`` drops
the record.

- ``Redact`` — mask denylisted keys (runs before any exporter).
- ``Sample`` — probabilistic head sampling that always keeps errors.
- ``Enrich`` — add static metadata fields.

Opt-in caller capture is planned for a later milestone (NFR-PERF-004).
"""

from __future__ import annotations

from obslog.processors.enrich import Enrich
from obslog.processors.redact import Redact
from obslog.processors.sample import Sample

__all__ = ["Enrich", "Redact", "Sample"]
