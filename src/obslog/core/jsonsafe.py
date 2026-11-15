"""Deterministic, always-valid JSON encoding (PRODUCT.md SCHEMA-005, DIAG-004, NFR-SEC-004).

Evidence must serialize the same way every time and must always be parseable by a
strict JSON consumer. ``dumps`` therefore differs from a bare ``json.dumps`` in three
ways, none of which costs anything on the common path:

- Values ``json`` cannot encode fall back to a *deterministic* stand-in: sets become
  sorted lists and other objects use their ``repr`` with any ``at 0x…`` memory address
  removed (a raw address differs on every run, which would break determinism).
- Non-finite floats are written as the strings ``"NaN"``, ``"Infinity"`` and
  ``"-Infinity"`` rather than the bare tokens ``json`` emits, which are not JSON.
- Structures ``json`` rejects outright (mixed-type keys under ``sort_keys``, circular
  references, excessive nesting) are sanitized and encoded instead of raising, so a
  record carrying one is delivered rather than lost.

The fast path is a single ``json.dumps`` call; the sanitizing pass runs only after that
call has already failed.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping

_ADDRESS = re.compile(r" at 0x[0-9A-Fa-f]+")
#: Nesting deeper than this is replaced by a marker in the sanitizing pass.
_MAX_DEPTH = 64
_CYCLE = "<cycle>"
_TOO_DEEP = "<max depth exceeded>"


def _stable_repr(obj: object) -> str:
    try:
        text = repr(obj)
    except Exception:
        return f"<unrepresentable {type(obj).__name__}>"
    return _ADDRESS.sub("", text)


def _sort_key(item: object) -> tuple[str, str]:
    return (type(item).__name__, _stable_repr(item))


def _fallback(obj: object) -> object:
    """``json`` ``default=`` hook: a deterministic stand-in for an unencodable value."""
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=_sort_key)
    return _stable_repr(obj)


def _key(key: object) -> str:
    if isinstance(key, str):
        return key
    if key is None or isinstance(key, (bool, int, float)):
        return json.dumps(key)  # the same spelling json uses for primitive keys
    return _stable_repr(key)


def _sanitize(obj: object, path: set[int], depth: int) -> object:
    if obj is None or isinstance(obj, (str, bool, int)):
        return obj
    if isinstance(obj, float):
        if math.isfinite(obj):
            return obj
        if math.isnan(obj):
            return "NaN"
        return "Infinity" if obj > 0 else "-Infinity"
    if isinstance(obj, (Mapping, list, tuple, set, frozenset)):
        if depth >= _MAX_DEPTH:
            return _TOO_DEEP
        marker = id(obj)
        if marker in path:
            return _CYCLE
        path.add(marker)
        try:
            if isinstance(obj, Mapping):
                return {_key(k): _sanitize(v, path, depth + 1) for k, v in obj.items()}
            items = sorted(obj, key=_sort_key) if isinstance(obj, (set, frozenset)) else obj
            return [_sanitize(item, path, depth + 1) for item in items]
        finally:
            path.discard(marker)
    return _stable_repr(obj)


def dumps(
    obj: object,
    *,
    sort_keys: bool = True,
    ensure_ascii: bool = False,
    indent: int | None = None,
    separators: tuple[str, str] | None = None,
) -> str:
    """Serialize ``obj`` to deterministic, strictly valid JSON; never raises on content."""
    try:
        return json.dumps(
            obj,
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            indent=indent,
            separators=separators,
            allow_nan=False,
            default=_fallback,
        )
    except (TypeError, ValueError, RecursionError):
        return json.dumps(
            _sanitize(obj, set(), 0),
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            indent=indent,
            separators=separators,
            allow_nan=False,
        )
