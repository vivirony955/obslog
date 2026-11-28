"""The incident document (PRODUCT.md DIAG-011, DIAG-012).

An :class:`Incident` is the evidence for one failure: the records of one execution
tree, the record that triggered capture, and an honest account of what the evidence is
missing. Its serialized form is a single, deterministic, self-contained document meant
to be handed to an external AI agent or a human (schema:
``schemas/obslog.incident.schema.json``).

The document is deliberately compact, because the consumer is often a model with a
finite context window:

- every record appears exactly once, in emission order, in ``records``;
- ``executions`` is a causal *outline* whose nodes point at records by index instead of
  repeating them, and say whether each scope had finished (``ok``/``error``) or was
  still ``open`` — in flight — when the evidence was captured;
- ``resource`` is hoisted to the document and omitted from each record that carries the
  same value.

Records inside the document remain valid Records (``resource`` is optional there), so a
consumer that already understands the Record schema needs nothing new to read them.

An incident is *pure*: it does not redact. Records reach a flight recorder already
redacted when a ``Redact`` processor runs in front of it (NFR-SEC-002).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from obslog.api.levels import Level
from obslog.core import jsonsafe
from obslog.core.record import Record
from obslog.diagnostics.bundle import build_bundle
from obslog.diagnostics.integrity import seal

if TYPE_CHECKING:
    from obslog.diagnostics.baseline import Sketch

#: Incident document schema version (independent of the Record and bundle versions).
#: 1.1 added the optional ``baseline`` and ``integrity`` sections (additive; ADR-0007).
INCIDENT_SCHEMA_VERSION = "1.1"

_ERROR = int(Level.ERROR)
#: Guard against malformed (cyclic) parent links when walking towards a root.
_MAX_DEPTH = 64


def is_completion(record: Record) -> bool:
    """Return whether ``record`` is the completion record of an ``operation()`` scope.

    An operation scope emits exactly one such record on exit: its ``event`` equals its
    ``operation`` and it carries ``duration_ns``.
    """
    return (
        record.duration_ns is not None
        and record.operation is not None
        and record.event == record.operation
    )


@dataclass(eq=False)  # nodes are compared by identity; their links may be cyclic
class _Outline:
    execution_id: str | None
    parent_execution: str | None
    operation: str | None
    status: str = "open"
    duration_ns: int | None = None
    records: list[int] = field(default_factory=list)
    children: list[_Outline] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "execution_id": self.execution_id,
            "parent_execution": self.parent_execution,
            "operation": self.operation,
            "status": self.status,
            "duration_ns": self.duration_ns,
            "records": self.records,
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True)
class Incident:
    """The evidence captured for one failure of one execution tree.

    Attributes:
        incident_id: Opaque identifier of this incident.
        fingerprint: Stable grouping key; incidents with the same fingerprint are the
            same kind of failure.
        records: The captured records, in emission order.
        trigger_index: Index into ``records`` of the record that triggered capture, or
            ``None`` for a manually requested snapshot.
        suppressed: How many incidents with this fingerprint were suppressed (by
            de-duplication or rate limiting) since the previous one that was produced.
        truncated: How many records of this execution tree are *absent* because a
            buffer or document limit dropped them. Non-zero means the evidence is
            incomplete.
        final: ``False`` for the first delivery of an incident, made the moment it
            triggers so the evidence survives a crash; ``True`` once the execution tree
            has settled and the records that followed the trigger are included. Both
            deliveries share one ``incident_id``.
        baseline: What recent successful executions of the same root operation had in
            common (DIAG-019), compared with these records in the document's
            ``baseline`` section; ``None`` when there is none to compare with.
    """

    incident_id: str
    fingerprint: str
    records: tuple[Record, ...]
    trigger_index: int | None = None
    suppressed: int = 0
    truncated: int = 0
    final: bool = True
    baseline: Sketch | None = field(default=None, compare=False)

    @property
    def trigger(self) -> Record | None:
        """The record that triggered capture, if any."""
        return None if self.trigger_index is None else self.records[self.trigger_index]

    @property
    def root(self) -> str | None:
        """Id of the root execution of the captured tree.

        ``None`` when the records are unscoped or span more than one execution tree
        (a snapshot of everything retained).
        """
        trigger = self.trigger
        if trigger is not None:
            return trigger.root_execution or trigger.execution_id
        roots = {record.root_execution or record.execution_id for record in self.records}
        return roots.pop() if len(roots) == 1 else None

    def to_dict(self, *, key: bytes | None = None, key_id: str | None = None) -> dict[str, object]:
        """Return the incident document (DIAG-011).

        It ends with an ``integrity`` section (DIAG-020): a SHA-256 digest of the rest of
        the document, or an HMAC-SHA256 when a ``key`` is given (``key_id`` names it for
        whoever verifies).
        """
        resource: Mapping[str, object] | None = None
        for record in self.records:
            if record.resource is not None:
                resource = record.resource
                break

        flat: list[dict[str, object]] = []
        nodes: dict[str | None, _Outline] = {}
        for index, record in enumerate(self.records):
            data = record.to_dict()
            if resource is not None and data.get("resource") == resource:
                del data["resource"]
            flat.append(data)

            node = nodes.get(record.execution_id)
            if node is None:
                node = nodes[record.execution_id] = _Outline(
                    execution_id=record.execution_id,
                    parent_execution=record.parent_execution,
                    operation=record.operation,
                )
            node.records.append(index)
            if node.operation is None and record.operation:
                node.operation = record.operation
            if node.parent_execution is None and record.parent_execution:
                node.parent_execution = record.parent_execution
            if is_completion(record):
                node.status = "error" if record.severity_number >= _ERROR else "ok"
                node.duration_ns = record.duration_ns

        # A parent that had emitted nothing when the incident was captured is a scope
        # still in flight. Give it a record-less node so its children group under it
        # and the failing path stays unbroken; its own parent is not yet knowable.
        for node in list(nodes.values()):
            parent = node.parent_execution
            if parent is not None and parent != node.execution_id and parent not in nodes:
                nodes[parent] = _Outline(execution_id=parent, parent_execution=None, operation=None)

        roots: list[_Outline] = []
        for execution_id, node in nodes.items():
            parent = node.parent_execution
            if parent is not None and parent != execution_id and parent in nodes:
                nodes[parent].children.append(node)
            else:
                roots.append(node)

        # Parent links normally form trees. Links made by hand can form a cycle; none of
        # its executions is then a root, and they would vanish from the outline. Cut
        # each cycle where it is first met, so every record stays reachable.
        reached: set[str | None] = set()
        pending = list(roots)
        for execution_id, node in nodes.items():
            while pending:
                current = pending.pop()
                if current.execution_id not in reached:
                    reached.add(current.execution_id)
                    pending.extend(current.children)
            if execution_id not in reached:
                nodes[node.parent_execution].children.remove(node)
                roots.append(node)
                pending.append(node)

        document: dict[str, object] = {
            "incident_version": INCIDENT_SCHEMA_VERSION,
            "incident_id": self.incident_id,
            "fingerprint": self.fingerprint,
            "final": self.final,
            "root": self.root,
            "trigger": self.trigger_index,
            "path": self._path(nodes),
            # Every stable error identifier in the evidence, first seen first: the join
            # keys a consumer routes and clusters by (DIAG-003), without a scan.
            "error_codes": list(
                dict.fromkeys(r.error_code for r in self.records if r.error_code is not None)
            ),
            "resource": dict(resource) if resource is not None else None,
            "stats": {
                "record_count": len(self.records),
                "execution_count": len(nodes),
                "truncated": self.truncated,
                "suppressed": self.suppressed,
            },
            "executions": [root.to_dict() for root in roots],
            "records": flat,
        }
        if self.baseline is not None:
            # How this execution differs from the successful ones (DIAG-019).
            document["baseline"] = self.baseline.compare(self.records)
        return seal(document, key=key, key_id=key_id)

    def _path(self, nodes: Mapping[str | None, _Outline]) -> list[str | None]:
        """Execution ids from the root of the outline down to the trigger's execution."""
        trigger = self.trigger
        if trigger is None:
            return []
        chain: list[str | None] = []
        current: str | None = trigger.execution_id
        for _ in range(_MAX_DEPTH):
            if current in chain or current not in nodes:
                break
            chain.append(current)
            parent = nodes[current].parent_execution
            if parent is None:
                break
            current = parent
        chain.reverse()
        return chain

    def to_json(
        self, *, indent: int | None = None, key: bytes | None = None, key_id: str | None = None
    ) -> str:
        """Serialize the incident document to deterministic, strictly valid JSON."""
        separators = (",", ":") if indent is None else None
        document = self.to_dict(key=key, key_id=key_id)
        return jsonsafe.dumps(document, indent=indent, separators=separators)

    def bundle(self) -> dict[str, object]:
        """Return the same records as a classic diagnostic bundle (DIAG-006)."""
        return build_bundle(self.records)
