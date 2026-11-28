"""Configuration (PRODUCT.md §12, CFG-001..008).

Planned: the typed config dataclass schema (canonical form), environment-variable
loading (``OBSLOG_*``), and YAML/JSON loaders that deserialize into the same schema.
YAML support is an optional extra (``obslog-sdk[yaml]``); the core never depends on a
YAML library. Implementation lands in milestone M2.
"""
