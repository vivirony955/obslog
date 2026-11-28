"""Configuration schema (PRODUCT.md §12, CFG-003, CFG-007, CFG-009, CFG-010).

``Config`` is the canonical, typed configuration form. YAML/JSON/env loaders all
deserialize into it (single validation path). ``resolve_components`` turns a validated
``Config`` into the concrete provider building blocks (sinks, processors, resource).
Validation fails fast with precise, actionable messages.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field

from obslog.api.levels import Level
from obslog.api.protocols import Formatter, Processor, Sink
from obslog.diagnostics.recorder import FlightRecorder, IncidentDirectory
from obslog.formatters import ConsoleFormatter, JsonFormatter
from obslog.processors import SECRET_PATTERNS, Redact, Sample
from obslog.sinks import File, Stream

_ALLOWED_KEYS = frozenset(
    {
        "level",
        "format",
        "sink",
        "path",
        "max_bytes",
        "backups",
        "redact",
        "redact_secrets",
        "sample_rate",
        "resource",
        "capture_level",
        "incident_dir",
        "incident_delivery",
        "capture_caller",
    }
)
_VALID_FORMATS = frozenset({"auto", "json", "console"})
_VALID_SINKS = frozenset({"stderr", "stdout", "file"})
_VALID_DELIVERIES = frozenset({"inline", "background"})
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off", ""})


@dataclass
class Config:
    """Validated, canonical configuration.

    ``sink: file`` writes rotating JSON lines to ``path`` (``max_bytes``, ``backups``).

    ``capture_level`` and ``incident_dir`` switch on the flight recorder (CFG-009):
    ``level`` stays what is shipped as it happens, ``capture_level`` (at or below it) is
    what is retained and released when an execution fails, and ``incident_dir`` is where
    an incident document is written for each failure. ``incident_delivery`` chooses
    whether incident handlers run on the emitting thread (``inline``, the default) or on
    the recorder's own thread (``background``; DIAG-017).

    ``redact`` lists keys to mask; ``redact_secrets`` also masks credential shapes that
    are recognizable on sight. ``capture_caller`` records each log call's source
    location.
    """

    level: str = "INFO"
    format: str = "auto"
    sink: str = "stderr"
    path: str | None = None
    max_bytes: int = 0
    backups: int = 5
    redact: tuple[str, ...] = ()
    redact_secrets: bool = False
    sample_rate: float = 1.0
    resource: Mapping[str, object] = field(default_factory=dict)
    capture_level: str | None = None
    incident_dir: str | None = None
    incident_delivery: str = "inline"
    capture_caller: bool = False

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
        path = cls._coerce_path("path", data.get("path"))
        if sink == "file" and path is None:
            raise ValueError("sink 'file' needs a path, e.g. path: /var/log/app/app.jsonl")
        if sink != "file" and path is not None:
            raise ValueError(f"path is only used with sink 'file', not sink {sink!r}")
        max_bytes = cls._coerce_count("max_bytes", data.get("max_bytes", 0))
        backups = cls._coerce_count("backups", data.get("backups", 5))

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

        capture_level = cls._coerce_capture_level(data.get("capture_level"), level)
        incident_dir = cls._coerce_path("incident_dir", data.get("incident_dir"))
        incident_delivery = str(data.get("incident_delivery", "inline"))
        if incident_delivery not in _VALID_DELIVERIES:
            raise ValueError(
                f"invalid incident_delivery {incident_delivery!r}; "
                f"valid: {sorted(_VALID_DELIVERIES)}"
            )
        if (capture_level is not None or incident_dir is not None) and sample_rate < 1.0:
            raise ValueError(
                "sample_rate cannot be combined with capture_level/incident_dir: sampling "
                "would discard evidence the flight recorder retains. The recorder already "
                "limits volume by shipping detail only for executions that fail."
            )

        return cls(
            level=level,
            format=fmt,
            sink=sink,
            path=path,
            max_bytes=max_bytes,
            backups=backups,
            redact=redact,
            redact_secrets=cls._coerce_flag("redact_secrets", data.get("redact_secrets", False)),
            sample_rate=sample_rate,
            resource=dict(resource),
            capture_level=capture_level,
            incident_dir=incident_dir,
            incident_delivery=incident_delivery,
            capture_caller=cls._coerce_flag("capture_caller", data.get("capture_caller", False)),
        )

    @staticmethod
    def _coerce_redact(value: object) -> tuple[str, ...]:
        if isinstance(value, str):
            raise ValueError("redact must be a list of keys, not a string")
        if not isinstance(value, (list, tuple)):
            raise ValueError(f"redact must be a list of keys, got {type(value).__name__}")
        return tuple(str(key) for key in value)

    @staticmethod
    def _coerce_capture_level(value: object, level: str) -> str | None:
        if value is None:
            return None
        capture_level = str(value)
        if Level.parse(capture_level) > Level.parse(level):
            raise ValueError(
                f"capture_level {capture_level!r} must not be above level {level!r}: records "
                "below the capture level are never built, so nothing would be retained"
            )
        return capture_level

    @staticmethod
    def _coerce_path(name: str, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, (str, os.PathLike)) or not os.fspath(value):
            raise ValueError(f"{name} must be a non-empty path, got {value!r}")
        return str(os.fspath(value))

    @staticmethod
    def _coerce_count(name: str, value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError(f"{name} must be a whole number >= 0, got {value!r}")
        try:
            count = int(value)
        except ValueError:
            raise ValueError(f"{name} must be a whole number >= 0, got {value!r}") from None
        if count < 0:
            raise ValueError(f"{name} must be a whole number >= 0, got {value!r}")
        return count

    @staticmethod
    def _coerce_flag(name: str, value: object) -> bool:
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in _TRUE:
            return True
        if text in _FALSE:
            return False
        raise ValueError(f"{name} must be true or false, got {value!r}")


@dataclass
class ResolvedConfig:
    """Concrete provider building blocks derived from a :class:`Config`."""

    level: str
    sinks: list[Sink]
    processors: list[Processor] | None
    resource: dict[str, object] | None
    capture_caller: bool = False


def resolve_components(config: Config) -> ResolvedConfig:
    """Build sinks, processors, and resource from a validated ``Config``."""
    formatter: Formatter | None = None
    if config.format == "json":
        formatter = JsonFormatter()
    elif config.format == "console":
        formatter = ConsoleFormatter()

    sink: Sink
    if config.sink == "file":
        assert config.path is not None  # validated in from_mapping
        sink = File(
            config.path, format=formatter, max_bytes=config.max_bytes, backups=config.backups
        )
    else:
        stream = sys.stderr if config.sink == "stderr" else sys.stdout
        sink = Stream(stream=stream, format=formatter)

    # The provider threshold is what gets *built*. With a flight recorder that is the
    # capture level; the recorder then ships only ``config.level`` and above (CFG-009).
    level = config.level
    if config.capture_level is not None or config.incident_dir is not None:
        handler = IncidentDirectory(config.incident_dir) if config.incident_dir else None
        sink = FlightRecorder(
            sink,
            live_level=config.level,
            on_incident=handler,
            delivery=config.incident_delivery,
        )
        if config.capture_level is not None:
            level = config.capture_level

    processors: list[Processor] = []
    if config.redact or config.redact_secrets:
        patterns = SECRET_PATTERNS if config.redact_secrets else ()
        processors.append(Redact(config.redact, patterns=patterns))
    if config.sample_rate < 1.0:
        processors.append(Sample(config.sample_rate))

    resource = dict(config.resource) or None
    return ResolvedConfig(
        level=level,
        sinks=[sink],
        processors=processors or None,
        resource=resource,
        capture_caller=config.capture_caller,
    )
