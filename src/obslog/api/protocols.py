"""Extension-point protocols (PRODUCT.md §14, EXT-001..002).

Extension happens through small, duck-typed ``typing.Protocol`` contracts — no base
classes, no inheritance (PRIN-006). The ``Sink`` contract is deliberately minimal
(``emit``) so third parties can implement it without depending on SDK internals;
optional lifecycle methods (``flush``/``close``) are discovered by capability, not
required.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping

    from obslog.api.levels import Level
    from obslog.core.record import Record


class Sink(Protocol):
    """A back-end that receives records (the minimal, stable contract; EXT-002)."""

    def emit(self, record: Record) -> None: ...


class Formatter(Protocol):
    """Serializes a record to a string at the edge of a sink."""

    def format(self, record: Record) -> str: ...


class Processor(Protocol):
    """An ordered, typed transform applied to records inside a sink (M2)."""

    def process(self, record: Record) -> Record | None: ...


class Exporter(Protocol):
    """A sink that delivers records to an external system, with a shutdown hook.

    An exporter is structurally a ``Sink`` (it has ``emit``); ``shutdown`` lets it
    flush and release resources. Batch delivery is offered by capability
    (``emit_batch``), discovered by the batching sink rather than required here.
    """

    def emit(self, record: Record) -> None: ...
    def shutdown(self) -> None: ...


class Clock(Protocol):
    """A time source (injectable for deterministic testing)."""

    def now(self) -> datetime: ...
    def monotonic_ns(self) -> int: ...


class IdGenerator(Protocol):
    """A correlation-id factory (injectable for deterministic testing)."""

    def __call__(self) -> str: ...


class ContextExtractor(Protocol):
    """Pulls correlation fields from an external source into ambient context (M5)."""

    def extract(self) -> Mapping[str, object]: ...


class Provider(Protocol):
    """The back-end a ``Logger`` dispatches to (dependency-inverted; PRIN-006)."""

    def is_enabled(self, level: Level) -> bool: ...
    def emit(self, record: Record) -> None: ...
    def now(self) -> datetime: ...
    def timestamp(self) -> str: ...
    def monotonic_ns(self) -> int: ...
    def new_id(self) -> str: ...

    @property
    def resource(self) -> Mapping[str, object]: ...

    @property
    def capture_caller(self) -> bool: ...
