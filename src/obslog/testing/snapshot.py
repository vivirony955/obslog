"""Snapshot testing helpers (PRODUCT.md FR-021).

Normalizes volatile fields (timestamps, durations, generated ids, host/pid, stack
traces) so records can be compared against golden snapshots. Correlation structure is
preserved: each distinct id maps to a stable token (``<id:1>``, ``<id:2>``, …) in order
of first appearance, so a parent/child relationship still shows up identically.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from obslog.core.record import Record

_VOLATILE_SCALARS = {
    "timestamp": "<timestamp>",
    "timestamp_monotonic_ns": "<monotonic>",
    "duration_ns": "<duration>",
}
_ID_FIELDS = frozenset(
    {"execution_id", "parent_execution", "root_execution", "span_id", "trace_id", "request_id"}
)
_VOLATILE_RESOURCE = {"host.name": "<host>", "process.pid": "<pid>"}


def _remap(value: str, id_map: dict[str, str]) -> str:
    token = id_map.get(value)
    if token is None:
        token = f"<id:{len(id_map) + 1}>"
        id_map[value] = token
    return token


def normalize_record(data: dict[str, object], id_map: dict[str, str]) -> dict[str, object]:
    """Return ``data`` with volatile values replaced by stable placeholders."""
    out: dict[str, object] = {}
    for key, value in data.items():
        if key in _VOLATILE_SCALARS:
            out[key] = _VOLATILE_SCALARS[key]
        elif key in _ID_FIELDS and isinstance(value, str):
            out[key] = _remap(value, id_map)
        elif key == "error" and isinstance(value, dict):
            error = dict(value)
            if "stack" in error:
                error["stack"] = "<stack>"
            out[key] = error
        elif key == "resource" and isinstance(value, dict):
            out[key] = {k: _VOLATILE_RESOURCE.get(k, v) for k, v in value.items()}
        else:
            out[key] = value
    return out


def snapshot(records: Iterable[Record]) -> list[dict[str, object]]:
    """Return normalized record dicts suitable for golden comparison (FR-021)."""
    id_map: dict[str, str] = {}
    return [normalize_record(record.to_dict(), id_map) for record in records]


def snapshot_json(records: Iterable[Record], *, indent: int | None = 2) -> str:
    """Return a deterministic, normalized snapshot as JSON."""
    return json.dumps(snapshot(records), sort_keys=True, ensure_ascii=False, indent=indent)
