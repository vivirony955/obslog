"""The Telemetry provider and default-provider management (PRODUCT.md §10, FR-003).

``Telemetry`` owns configuration (level threshold, sink graph, resource, clock, id
generator) and dispatches records to its sinks with per-sink failure isolation
(NFR-MAINT-004). There is at most one *explicit* default provider, created lazily
with a zero-config default (CFG-006); ``configure`` reconfigures that same instance
in place so existing default-bound loggers observe the change. Isolated providers are
always constructible to avoid global state (PRIN-007).
"""

from __future__ import annotations

import contextlib
import os
import socket
import sys
import threading
from collections.abc import Iterable, Mapping
from datetime import datetime

from obslog.api.levels import Level
from obslog.api.logger import Logger
from obslog.api.protocols import Clock, IdGenerator, Processor, Sink
from obslog.core.clock import SystemClock
from obslog.core.ids import default_id_generator
from obslog.sinks.multi import Multi
from obslog.sinks.pipeline import Pipeline
from obslog.sinks.stream import Stream


def _coerce_threshold(level: Level | str | int) -> int:
    """Coerce a level specifier to a numeric threshold.

    Plain integers are treated as raw severity thresholds (allowing values above
    CRITICAL to disable everything); names and ``Level`` values map to their severity
    number.
    """
    if isinstance(level, int) and not isinstance(level, (bool, Level)):
        return level
    return int(Level.parse(level))


def _default_resource() -> dict[str, object]:
    return {"host.name": socket.gethostname(), "process.pid": os.getpid()}


def _default_sink() -> Sink:
    # Zero-config default: console on a TTY, JSON otherwise (CFG-006). Stream
    # auto-detects when no formatter is given.
    return Stream()


def _compose_sinks(
    sinks: Iterable[Sink] | None, processors: Iterable[Processor] | None
) -> tuple[Sink, ...]:
    """Compose the effective sink graph.

    Processors run inside a single ``Pipeline`` placed in front of the sinks (fanning
    out via ``Multi`` when there is more than one), so the ordered processor stage
    lives inside a sink and runs before any exporter (FR-004, NFR-SEC-002).
    """
    base = tuple(sinks) if sinks is not None else (_default_sink(),)
    procs = tuple(processors) if processors is not None else ()
    if not procs:
        return base
    inner = base[0] if len(base) == 1 else Multi(*base)
    return (Pipeline(procs, inner),)


def _handle_sink_error(sink: Sink, exc: Exception) -> None:
    # Failure isolation: a sink error must never crash the application (NFR-MAINT-004).
    with contextlib.suppress(Exception):
        print(
            f"[obslog] sink {type(sink).__name__} failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


class Telemetry:
    """An isolated observability provider: configuration plus a sink graph."""

    def __init__(
        self,
        *,
        level: Level | str | int = Level.INFO,
        sinks: Iterable[Sink] | None = None,
        processors: Iterable[Processor] | None = None,
        resource: Mapping[str, object] | None = None,
        clock: Clock | None = None,
        id_generator: IdGenerator | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._threshold: int = int(Level.INFO)
        self._sinks: tuple[Sink, ...] = ()
        self._resource: dict[str, object] = {}
        self._clock: Clock = SystemClock()
        self._idgen: IdGenerator = default_id_generator
        self._reconfigure(
            level=level,
            sinks=sinks,
            processors=processors,
            resource=resource,
            clock=clock,
            id_generator=id_generator,
        )

    def _reconfigure(
        self,
        *,
        level: Level | str | int = Level.INFO,
        sinks: Iterable[Sink] | None = None,
        processors: Iterable[Processor] | None = None,
        resource: Mapping[str, object] | None = None,
        clock: Clock | None = None,
        id_generator: IdGenerator | None = None,
    ) -> None:
        with self._lock:
            self._threshold = _coerce_threshold(level)
            self._sinks = _compose_sinks(sinks, processors)
            self._resource = dict(resource) if resource is not None else _default_resource()
            self._clock = clock if clock is not None else SystemClock()
            self._idgen = id_generator if id_generator is not None else default_id_generator

    # -- Provider protocol -------------------------------------------------

    def is_enabled(self, level: Level) -> bool:
        return int(level) >= self._threshold

    def emit(self, record: object) -> None:
        for sink in self._sinks:
            try:
                sink.emit(record)  # type: ignore[arg-type]
            except Exception as exc:
                _handle_sink_error(sink, exc)

    def now(self) -> datetime:
        return self._clock.now()

    def monotonic_ns(self) -> int:
        return self._clock.monotonic_ns()

    def new_id(self) -> str:
        return self._idgen()

    @property
    def resource(self) -> Mapping[str, object]:
        return self._resource

    # -- logger acquisition ------------------------------------------------

    def get_logger(self, name: str | None = None) -> Logger:
        """Return a logger bound to this provider (API-013)."""
        return Logger(self, name or "obslog", {})

    # -- capture support (used by obslog.testing) --------------------------

    def _snapshot(self) -> tuple[int, tuple[Sink, ...]]:
        return (self._threshold, self._sinks)

    def _swap(self, *, threshold: int, sinks: Iterable[Sink]) -> None:
        with self._lock:
            self._threshold = threshold
            self._sinks = tuple(sinks)

    def _restore(self, state: tuple[int, tuple[Sink, ...]]) -> None:
        with self._lock:
            self._threshold, self._sinks = state


# -- the explicit default provider (PRIN-007) ------------------------------

_default: Telemetry | None = None
_default_lock = threading.Lock()


def _get_default() -> Telemetry:
    global _default
    provider = _default
    if provider is None:
        with _default_lock:
            if _default is None:
                _default = Telemetry()  # zero-config default (CFG-006)
            provider = _default
    return provider


def configure(
    *,
    level: Level | str | int = Level.INFO,
    sinks: Iterable[Sink] | None = None,
    processors: Iterable[Processor] | None = None,
    resource: Mapping[str, object] | None = None,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
) -> Telemetry:
    """Configure the default provider in place and return it (API-009).

    Unspecified options reset to their defaults (this is a full replace, not a merge).
    Reconfiguring in place means loggers already obtained from :func:`get_logger`
    observe the new configuration.
    """
    provider = _get_default()
    provider._reconfigure(
        level=level,
        sinks=sinks,
        processors=processors,
        resource=resource,
        clock=clock,
        id_generator=id_generator,
    )
    return provider


def configure_from_mapping(mapping: Mapping[str, object], **overrides: object) -> Telemetry:
    """Configure the default provider from a config mapping (CFG-003, CFG-004)."""
    from obslog.config.schema import Config, resolve_components

    merged = dict(mapping)
    merged.update({k: v for k, v in overrides.items() if v is not None})
    return _apply_config(resolve_components(Config.from_mapping(merged)))


def configure_from_env(**overrides: object) -> Telemetry:
    """Configure the default provider from ``OBSLOG_*`` env vars (CFG-005)."""
    from obslog.config.loaders import resolve
    from obslog.config.schema import resolve_components

    return _apply_config(resolve_components(resolve(use_env=True, overrides=overrides or None)))


def configure_from_file(path: str, **overrides: object) -> Telemetry:
    """Configure the default provider from a YAML/JSON file (CFG-004, CFG-008).

    Precedence is defaults < file < environment variables < ``overrides`` (CFG-002).
    """
    from obslog.config.loaders import resolve
    from obslog.config.schema import resolve_components

    cfg = resolve(file=path, use_env=True, overrides=overrides or None)
    return _apply_config(resolve_components(cfg))


def _apply_config(resolved: object) -> Telemetry:
    # ``resolved`` is a config.schema.ResolvedConfig; typed loosely to keep this module
    # free of a hard import dependency on the config package.
    from obslog.config.schema import ResolvedConfig

    assert isinstance(resolved, ResolvedConfig)
    return configure(
        level=resolved.level,
        sinks=resolved.sinks,
        processors=resolved.processors,
        resource=resolved.resource,
    )


def get_logger(name: str | None = None) -> Logger:
    """Return a logger bound to the default provider (API-001)."""
    return _get_default().get_logger(name)


def new_id() -> str:
    """Return a new correlation id from the default provider's generator (API-008)."""
    return _get_default().new_id()
