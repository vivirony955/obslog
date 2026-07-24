"""SDK implementation / back-end (PRODUCT.md §7, §8, §11).

Houses the immutable, schema-versioned ``Record`` (the data contract; see
``schemas/obslog.record.schema.json``), the ``contextvars``-based correlation model,
the ``Telemetry`` provider and default-provider management, the sink-graph dispatch
with level gating, and the injectable clock and id generator.

Implementation lands in milestone M1.
"""
