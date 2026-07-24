"""Diagnostic bundle exporter (PRODUCT.md DIAG-006).

A diagnostic bundle serializes a correlated execution subtree into a single,
deterministically-ordered document an external AI agent (or human) can consume to
reconstruct execution. The bundle contains both a flat, ordered ``records`` list and a
causal ``executions`` tree built from ``execution_id``/``parent_execution``.

The bundle is *pure*: it does not redact. To produce a redacted bundle, place a
``Redact`` processor before the :class:`BundleSink` in a
:class:`~obslog.sinks.pipeline.Pipeline` (NFR-SEC-002). The schema is published at
``schemas/obslog.bundle.schema.json``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from obslog.core.record import Record

#: Diagnostic bundle schema version (independent of the Record schema version).
BUNDLE_SCHEMA_VERSION = "1.0"


@dataclass
class _Node:
    execution_id: str | None
    parent_execution: str | None
    operation: str | None
    records: list[dict[str, object]] = field(default_factory=list)
    children: list[_Node] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "execution_id": self.execution_id,
            "parent_execution": self.parent_execution,
            "operation": self.operation,
            "records": self.records,
            "children": [child.to_dict() for child in self.children],
        }


def build_bundle(
    records: Iterable[Record], *, resource: Mapping[str, object] | None = None
) -> dict[str, object]:
    """Build a deterministic diagnostic bundle from ``records`` (DIAG-006)."""
    recs = list(records)

    nodes: dict[str | None, _Node] = {}
    order: list[str | None] = []
    for record in recs:
        node = nodes.get(record.execution_id)
        if node is None:
            node = _Node(
                execution_id=record.execution_id,
                parent_execution=record.parent_execution,
                operation=record.operation,
            )
            nodes[record.execution_id] = node
            order.append(record.execution_id)
        node.records.append(record.to_dict())
        if record.operation and node.operation is None:
            node.operation = record.operation
        if record.parent_execution and node.parent_execution is None:
            node.parent_execution = record.parent_execution

    roots: list[_Node] = []
    for execution_id in order:
        node = nodes[execution_id]
        parent = node.parent_execution
        if parent is not None and parent != execution_id and parent in nodes:
            nodes[parent].children.append(node)
        else:
            roots.append(node)

    bundle_resource = resource if resource is not None else (recs[0].resource if recs else None)
    return {
        "bundle_version": BUNDLE_SCHEMA_VERSION,
        "record_count": len(recs),
        "resource": dict(bundle_resource) if bundle_resource is not None else None,
        "executions": [node.to_dict() for node in roots],
        "records": [record.to_dict() for record in recs],
    }


def bundle_to_json(bundle: Mapping[str, object], *, indent: int | None = None) -> str:
    """Serialize a bundle to deterministic JSON (DIAG-004)."""
    return json.dumps(bundle, sort_keys=True, ensure_ascii=False, default=repr, indent=indent)


class BundleSink:
    """A sink that collects records and produces diagnostic bundles on demand."""

    def __init__(self) -> None:
        self.records: list[Record] = []

    def emit(self, record: Record) -> None:
        self.records.append(record)

    def bundle(self, *, resource: Mapping[str, object] | None = None) -> dict[str, object]:
        """Return the diagnostic bundle for the records collected so far."""
        return build_bundle(self.records, resource=resource)

    def to_json(self, *, indent: int | None = None) -> str:
        """Return the collected bundle as deterministic JSON."""
        return bundle_to_json(self.bundle(), indent=indent)

    def clear(self) -> None:
        """Discard all collected records."""
        self.records.clear()
