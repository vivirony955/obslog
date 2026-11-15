"""Record processors (PRODUCT.md §7, FR-004, NFR-SEC-001..002, NFR-SEC-007).

Processors are an ordered, typed stage that runs inside a
:class:`~obslog.sinks.pipeline.Pipeline` sink, before the formatter/exporter. Each
implements the ``process(record) -> Record | None`` protocol; returning ``None`` drops
the record.

- ``Redact`` — mask secrets by key, inside text, and by pattern (runs before any
  exporter). ``SECRET_PATTERNS`` is a ready-made set of credential shapes for it.
- ``Sample`` — head sampling per execution tree that always keeps errors.
- ``Enrich`` — add static metadata fields.
"""

from __future__ import annotations

from obslog.processors.enrich import Enrich
from obslog.processors.redact import SECRET_PATTERNS, Redact
from obslog.processors.sample import Sample

__all__ = ["SECRET_PATTERNS", "Enrich", "Redact", "Sample"]
