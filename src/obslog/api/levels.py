"""Severity levels (PRODUCT.md §9, API-010..012).

Named levels map to OpenTelemetry-aligned severity numbers so future OTLP export is
lossless and ordering is stable. Intra-band values (e.g. 2-4, 6-8) are reserved for
future fine-grained levels without breaking ordering.
"""

from __future__ import annotations

from enum import IntEnum


class Level(IntEnum):
    """An obslog severity level with an OpenTelemetry-aligned severity number."""

    TRACE = 1
    DEBUG = 5
    INFO = 9
    WARNING = 13
    ERROR = 17
    CRITICAL = 21

    @property
    def severity_number(self) -> int:
        """The OpenTelemetry-aligned numeric severity (API-011)."""
        return int(self)

    @property
    def severity_text(self) -> str:
        """The canonical text name of this level."""
        return self.name

    @classmethod
    def parse(cls, value: Level | str | int) -> Level:
        """Coerce ``value`` (a ``Level``, a name, or an exact numeric value) to a ``Level``.

        Raises ``ValueError`` with the list of valid names for unknown strings
        (CFG-007), and ``TypeError`` for unsupported types.
        """
        if isinstance(value, Level):
            return value
        if isinstance(value, str):
            try:
                return cls[value.strip().upper()]
            except KeyError:
                valid = ", ".join(level.name for level in cls)
                raise ValueError(f"unknown level {value!r}; valid levels: {valid}") from None
        if isinstance(value, int) and not isinstance(value, bool):
            try:
                return cls(value)
            except ValueError:
                valid = ", ".join(f"{level.name}={int(level)}" for level in cls)
                raise ValueError(f"no level with severity number {value}; valid: {valid}") from None
        raise TypeError(f"cannot parse level from {type(value).__name__}")
