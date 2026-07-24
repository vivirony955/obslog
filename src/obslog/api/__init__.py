"""Stable facade layer (PRODUCT.md §7, §10).

This layer defines what users import: the immutable ``Logger`` facade, the
level/severity model, and the extension protocols (``Sink``, ``Processor``,
``Formatter``, ``Exporter``, ``ContextExtractor``, ``IdGenerator``, ``Clock``).

Layering rule (ADR-0001): nothing in ``obslog.api`` may import concrete back-end
implementations from ``obslog.core`` or the sink/formatter packages. The facade
depends only on protocols. Implementation lands in milestone M1.
"""
