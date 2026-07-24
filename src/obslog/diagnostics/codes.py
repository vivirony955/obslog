"""Error-code registry (PRODUCT.md DIAG-003).

The SDK defines **no** error codes itself (PRIN-002). Applications optionally register
their stable, namespaced codes — with descriptive metadata — so codes can be validated
and records annotated. The registry is an opt-in convenience, not a requirement.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


class UnknownErrorCode(LookupError):
    """Raised when a record carries an error code absent from a registry."""


@dataclass(frozen=True)
class ErrorCode:
    """A registered, stable error identifier with optional descriptive metadata."""

    code: str
    description: str = ""
    category: str | None = None
    retryable: bool | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)


class CodeRegistry:
    """An application-owned collection of stable error codes."""

    def __init__(self) -> None:
        self._codes: dict[str, ErrorCode] = {}

    def register(
        self,
        code: str,
        *,
        description: str = "",
        category: str | None = None,
        retryable: bool | None = None,
        **metadata: object,
    ) -> ErrorCode:
        """Register ``code`` and return the created :class:`ErrorCode`."""
        entry = ErrorCode(
            code=code,
            description=description,
            category=category,
            retryable=retryable,
            metadata=metadata,
        )
        self._codes[code] = entry
        return entry

    def add(self, entry: ErrorCode) -> None:
        """Register a pre-built :class:`ErrorCode`."""
        self._codes[entry.code] = entry

    def get(self, code: str) -> ErrorCode | None:
        """Return the registered entry for ``code``, or ``None``."""
        return self._codes.get(code)

    def __contains__(self, code: object) -> bool:
        return isinstance(code, str) and code in self._codes

    def codes(self) -> Mapping[str, ErrorCode]:
        """Return a read-only view of all registered codes."""
        return dict(self._codes)
