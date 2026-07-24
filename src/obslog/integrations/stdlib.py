"""Standard-library ``logging`` bridge (PRODUCT.md NFR-COMPAT-002).

Two directions:

- :class:`LoggingSink` forwards obslog records into the stdlib ``logging`` system, so
  obslog output flows through existing handlers/config.
- :class:`ObslogHandler` is a ``logging.Handler`` that converts stdlib ``LogRecord``\\s
  into obslog records, so logs from third-party libraries flow into obslog.

Do not wire both directions between the same loggers, or you create a feedback loop.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from obslog.api.levels import Level
from obslog.core.provider import get_logger

if TYPE_CHECKING:
    from obslog.api.logger import Logger
    from obslog.core.record import Record

# obslog severity number -> stdlib logging level.
_TO_STDLIB = (
    (21, logging.CRITICAL),
    (17, logging.ERROR),
    (13, logging.WARNING),
    (9, logging.INFO),
    (5, logging.DEBUG),
)


def to_stdlib_level(severity_number: int) -> int:
    """Map an obslog severity number to a stdlib logging level."""
    for threshold, level in _TO_STDLIB:
        if severity_number >= threshold:
            return level
    return 5  # TRACE has no stdlib equivalent; below DEBUG.


def from_stdlib_level(levelno: int) -> Level:
    """Map a stdlib logging level to an obslog :class:`~obslog.api.levels.Level`."""
    if levelno >= logging.CRITICAL:
        return Level.CRITICAL
    if levelno >= logging.ERROR:
        return Level.ERROR
    if levelno >= logging.WARNING:
        return Level.WARNING
    if levelno >= logging.INFO:
        return Level.INFO
    if levelno >= logging.DEBUG:
        return Level.DEBUG
    return Level.TRACE


class LoggingSink:
    """A sink that forwards obslog records into the stdlib ``logging`` system."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self._logger = logger if logger is not None else logging.getLogger("obslog")

    def emit(self, record: Record) -> None:
        message = record.message if record.message is not None else record.event
        self._logger.log(
            to_stdlib_level(record.severity_number),
            message,
            extra={"obslog_record": record.to_dict()},
        )


class ObslogHandler(logging.Handler):
    """A ``logging.Handler`` that converts stdlib records into obslog records."""

    def __init__(self, logger: Logger | None = None) -> None:
        super().__init__()
        self._log = logger if logger is not None else get_logger("stdlib")

    def emit(self, record: logging.LogRecord) -> None:
        fields: dict[str, object] = {
            "message": record.getMessage(),
            "component": record.name,
            "logger.module": record.module,
            "logger.line": record.lineno,
        }
        if record.exc_info and record.exc_info[1] is not None:
            fields["error"] = record.exc_info[1]
        self._log.log(from_stdlib_level(record.levelno), record.name or "log", **fields)
