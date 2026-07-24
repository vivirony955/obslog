"""Configuration schema (PRODUCT.md §12, CFG-003, CFG-007).

``Config`` is the canonical, typed configuration form. YAML/JSON/env loaders all
deserialize into it (single validation path). ``resolve_components`` turns a validated
``Config`` into the concrete provider building blocks (sinks, processors, resource).
Validation fails fast with precise, actionable messages.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from obslog.api.levels import Level
from obslog.api.protocols import Formatter, Processor, Sink
from obslog.formatters import ConsoleFormatter, JsonFormatter
from obslog.processors import Redact, Sample
from obslog.sinks import Stream

_ALLOWED_KEYS = frozenset({"level", "format", "sink", "redact", "sample_rate", "resource"})
_VALID_FORMATS = frozenset({"auto", "json", "console"})
_VALID_SINKS = frozenset({"stderr", "stdout"})


@dataclass
class Config:
    """Validated, canonical configuration."""

    level: str = "INFO"
    format: str = "auto"
    sink: str = "stderr"
    redact: tuple[str, ...] = ()
    sample_rate: float = 1.0
    resource: Mapping[str, object] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> Config:
        """Validate ``data`` and build a ``Config`` (CFG-007)."""
        unknown = set(data) - _ALLOWED_KEYS
        if unknown:
            raise ValueError(
                f"unknown config keys: {sorted(unknown)}; allowed: {sorted(_ALLOWED_KEYS)}"
            )

        level = str(data.get("level", "INFO"))
        Level.parse(level)  # validates; raises ValueError with valid names

        fmt = str(data.get("format", "auto"))
        if fmt not in _VALID_FORMATS:
            raise ValueError(f"invalid format {fmt!r}; valid: {sorted(_VALID_FORMATS)}")

        sink = str(data.get("sink", "stderr"))
        if sink not in _VALID_SINKS:
            raise ValueError(f"invalid sink {sink!r}; valid: {sorted(_VALID_SINKS)}")

        redact = cls._coerce_redact(data.get("redact", ()))

        try:
            sample_rate = float(data.get("sample_rate", 1.0))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ValueError(
                f"sample_rate must be a number, got {data.get('sample_rate')!r}"
            ) from None

        resource = data.get("resource", {})
        if not isinstance(resource, Mapping):
            raise ValueError(f"resource must be a mapping, got {type(resource).__name__}")

        return cls(
            level=level,
            format=fmt,
            sink=sink,
            redact=redact,
            sample_rate=sample_rate,
            resource=dict(resource),
        )

    @staticmethod
    def _coerce_redact(value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            raise ValueError("redact must be a list of keys, not a string")
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"redact must be a list of keys, got {type(value).__name__}")
        return tuple(str(key) for key in value)


@dataclass
class ResolvedConfig:
    """Concrete provider building blocks derived from a :class:`Config`."""

    level: str
    sinks: list[Sink]
    processors: list[Processor] | None
    resource: dict[str, object] | None


def resolve_components(config: Config) -> ResolvedConfig:
    """Build sinks, processors, and resource from a validated ``Config``."""
    formatter: Formatter | None = None
    if config.format == "json":
        formatter = JsonFormatter()
    elif config.format == "console":
        formatter = ConsoleFormatter()

    stream = sys.stderr if config.sink == "stderr" else sys.stdout
    sinks: list[Sink] = [Stream(stream=stream, format=formatter)]

    processors: list[Processor] = []
    if config.redact:
        processors.append(Redact(config.redact))
    if config.sample_rate < 1.0:
        processors.append(Sample(config.sample_rate))

    resource = dict(config.resource) or None
    return ResolvedConfig(
        level=config.level, sinks=sinks, processors=processors or None, resource=resource
    )
