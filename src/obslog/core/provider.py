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
import threading
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Callable

from obslog.api.levels import Level
from obslog.api.logger import Logger
from obslog.api.protocols import Clock, IdGenerator, Processor, Sink
from obslog.core import forksafe
from obslog.core.clock import SystemClock
from obslog.core.ids import default_id_generator
from obslog.core.notices import Notices
from obslog.core.record import Record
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


def _call_capability(sinks: Iterable[Sink], *names: str) -> None:
    """Call the first of ``names`` each sink offers; one sink failing stops no other."""
    for sink in sinks:
        for name in names:
            method = getattr(sink, name, None)
            if callable(method):
                with contextlib.suppress(Exception):
                    method()
                break


class _Notices:
    """The default failure policy: say so on stderr, but never flood it.

    A sink that fails usually keeps failing — once per record. The first failure of a
    sink is reported at once; after that at most one line per sink every few seconds,
    carrying the number of failures in between (NFR-MAINT-004).
    """

    def __init__(self) -> None:
        self._notices = Notices()

    def __call__(self, sink: Sink, exc: Exception) -> None:
        name = type(sink).__name__
        self._notices(name, f"sink {name} failed: {type(exc).__name__}: {exc}")


class Telemetry:
    """An isolated observability provider: configuration plus a sink graph.

    Args:
        level: Threshold below which nothing is built or emitted.
        sinks: Where records go; the zero-config default when omitted.
        processors: Ordered transforms run in front of every sink (redaction first).
        resource: Attributes describing the emitting entity.
        clock: Time source (injectable for deterministic tests).
        id_generator: Correlation-id factory (injectable for deterministic tests).
        on_error: Called as ``on_error(sink, exception, record)`` when a sink fails,
            instead of the default notice on stderr — to count failures, alert, or
            divert the record. It must not raise; if it does, that is ignored too.
        capture_caller: Record the source location of each log call (``function`` and
            ``caller``). Off by default because it inspects the stack (NFR-PERF-004).
    """

    def __init__(
        self,
        *,
        level: Level | str | int = Level.INFO,
        sinks: Iterable[Sink] | None = None,
        processors: Iterable[Processor] | None = None,
        resource: Mapping[str, object] | None = None,
        clock: Clock | None = None,
        id_generator: IdGenerator | None = None,
        on_error: Callable[[Sink, Exception, Record], None] | None = None,
        capture_caller: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._threshold: int = int(Level.INFO)
        self._sinks: tuple[Sink, ...] = ()
        self._resource: dict[str, object] = {}
        self._clock: Clock = SystemClock()
        self._timestamp: Callable[[], str] = self._clock_timestamp
        self._idgen: IdGenerator = default_id_generator
        self._on_error: Callable[[Sink, Exception, Record], None] | None = None
        self._notices = _Notices()
        self._capture_caller = False
        self._sink_errors = 0
        self._pid = os.getpid()
        forksafe.track(self)
        self._reconfigure(
            level=level,
            sinks=sinks,
            processors=processors,
            resource=resource,
            clock=clock,
            id_generator=id_generator,
            on_error=on_error,
            capture_caller=capture_caller,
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
        on_error: Callable[[Sink, Exception, Record], None] | None = None,
        capture_caller: bool = False,
    ) -> None:
        with self._lock:
            replaced = self._sinks
            self._threshold = _coerce_threshold(level)
            self._sinks = _compose_sinks(sinks, processors)
            self._resource = dict(resource) if resource is not None else _default_resource()
            self._pid = os.getpid()
            self._clock = clock if clock is not None else SystemClock()
            # A clock may offer a faster ``timestamp()``; otherwise format ``now()``.
            fast = getattr(self._clock, "timestamp", None)
            self._timestamp = fast if callable(fast) else self._clock_timestamp
            self._idgen = id_generator if id_generator is not None else default_id_generator
            self._on_error = on_error
            self._capture_caller = bool(capture_caller)
        # Whatever the outgoing sinks still hold belongs to the old configuration:
        # deliver it now rather than strand it.
        _call_capability(replaced, "flush")

    def _clock_timestamp(self) -> str:
        return self._clock.now().isoformat()

    # -- Provider protocol -------------------------------------------------

    def is_enabled(self, level: Level) -> bool:
        return int(level) >= self._threshold

    def emit(self, record: Record) -> None:
        for sink in self._sinks:
            try:
                sink.emit(record)
            except Exception as exc:
                self._sink_failed(sink, exc, record)

    def now(self) -> datetime:
        return self._clock.now()

    def timestamp(self) -> str:
        return self._timestamp()

    def monotonic_ns(self) -> int:
        return self._clock.monotonic_ns()

    def new_id(self) -> str:
        return self._idgen()

    @property
    def resource(self) -> Mapping[str, object]:
        return self._resource

    @property
    def capture_caller(self) -> bool:
        return self._capture_caller

    # -- failure isolation -------------------------------------------------

    def _sink_failed(self, sink: Sink, exc: Exception, record: Record) -> None:
        # A sink error must never reach the application (NFR-MAINT-004).
        self._sink_errors += 1
        handler = self._on_error
        if handler is None:
            self._notices(sink, exc)
            return
        with contextlib.suppress(Exception):
            handler(sink, exc, record)

    # -- lifecycle ---------------------------------------------------------

    def flush(self) -> None:
        """Deliver whatever the sinks are holding (buffered batches, open incidents).

        Call it where the process may stop without a clean exit: before a serverless
        function freezes, at the end of a job, in a termination handler. Safe to call
        at any time and more than once; one sink failing does not stop the others.
        """
        _call_capability(self._sinks, "flush")

    def shutdown(self) -> None:
        """Flush, then release what the sinks hold (threads, connections, files).

        Sinks are closed through whichever of ``close``/``shutdown`` they offer. The
        provider stays usable, but a closed sink may no longer deliver.
        """
        self.flush()
        _call_capability(self._sinks, "close", "shutdown")

    def stats(self) -> dict[str, int]:
        """Return counters about the provider itself: ``sink_errors`` so far."""
        return {"sink_errors": self._sink_errors}

    # -- logger acquisition ------------------------------------------------

    def get_logger(self, name: str | None = None) -> Logger:
        """Return a logger bound to this provider (API-013)."""
        return Logger(self, name or "obslog", {})

    def _after_fork(self) -> None:
        # A reconfiguration in progress on another thread at the fork never finishes.
        self._lock = threading.Lock()
        # Every worker of a pre-fork server would otherwise report its parent's pid,
        # and records of different processes would be taken for one (FR-031).
        resource = self._resource
        if resource.get("process.pid") == self._pid:
            self._resource = {**resource, "process.pid": os.getpid()}
        self._pid = os.getpid()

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
    on_error: Callable[[Sink, Exception, Record], None] | None = None,
    capture_caller: bool = False,
) -> Telemetry:
    """Configure the default provider in place and return it (API-009).

    Unspecified options reset to their defaults (this is a full replace, not a merge).
    Reconfiguring in place means loggers already obtained from :func:`get_logger`
    observe the new configuration. The sinks being replaced are flushed first. See
    :class:`Telemetry` for the options.
    """
    provider = _get_default()
    provider._reconfigure(
        level=level,
        sinks=sinks,
        processors=processors,
        resource=resource,
        clock=clock,
        id_generator=id_generator,
        on_error=on_error,
        capture_caller=capture_caller,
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
        capture_caller=resolved.capture_caller,
    )


def get_logger(name: str | None = None) -> Logger:
    """Return a logger bound to the default provider (API-001)."""
    return _get_default().get_logger(name)


def new_id() -> str:
    """Return a new correlation id from the default provider's generator (API-008)."""
    return _get_default().new_id()


def flush() -> None:
    """Flush the default provider's sinks, if it has been created (see ``Telemetry.flush``)."""
    provider = _default
    if provider is not None:
        provider.flush()


def shutdown() -> None:
    """Flush and close the default provider's sinks, if it has been created."""
    provider = _default
    if provider is not None:
        provider.shutdown()
