"""Human/developer-friendly console formatter (PRODUCT.md §7).

Renders a compact, readable single line: ``timestamp LEVEL event  key=value …``.
Optimized for reading during development, not for machine parsing — use the JSON
formatter for that.
"""

from __future__ import annotations

from obslog.core.record import Record

# Fields rendered in the header (or intentionally omitted from the trailing kv list).
_HEADER = frozenset(
    {
        "schema_version",
        "timestamp",
        "timestamp_monotonic_ns",
        "level",
        "severity_number",
        "severity_text",
        "event",
        "resource",
        "module",
        "message",
        "metadata",
    }
)


def _fmt(value: object) -> str:
    return repr(value) if isinstance(value, (dict, list)) else str(value)


class ConsoleFormatter:
    """Render a Record as a compact, human-readable line."""

    def format(self, record: Record) -> str:
        d = record.to_dict()
        parts = [f"{d.get('timestamp', '')} {d.get('severity_text', '')!s:<8} {d.get('event', '')}"]
        for key, value in d.items():
            if key in _HEADER:
                continue
            parts.append(f"{key}={_fmt(value)}")
        metadata = d.get("metadata")
        if isinstance(metadata, dict):
            for key, value in metadata.items():
                parts.append(f"{key}={_fmt(value)}")
        message = d.get("message")
        if message is not None:
            parts.append(f"- {message}")
        return "  ".join(parts)
