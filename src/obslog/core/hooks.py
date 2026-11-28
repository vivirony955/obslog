"""Process hooks: evidence for the ways a process ends (PRODUCT.md API-021).

Three ways a Python process loses evidence without any log call failing:

- an exception nobody caught ends the program (``sys.excepthook``), or ends a thread
  (``threading.excepthook``) while the program carries on, and nothing records it;
- the process is told to stop with ``SIGTERM`` — what a container runtime, systemd and
  most supervisors send — whose default action ends the interpreter at once: ``atexit``
  handlers never run, so buffered batches and open incidents are gone.

:func:`install_hooks` closes all three, and is opt-in: importing obslog never installs
anything (NFR-COMPAT-005). The hooks record the event, deliver what the sinks hold, and
then do exactly what would have happened without them — the previous hook runs, and a
signal whose previous action was the default still ends the process with that signal.

A signal handler runs on the main thread between two bytecodes, possibly while that
thread holds a lock inside a sink. The handler therefore does its work on a helper
thread and waits for it for ``timeout`` seconds at most, so it cannot deadlock the
process it is trying to end.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading
from collections.abc import Iterable
from types import FrameType, TracebackType
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from obslog.core.provider import Telemetry

_SignalHandler = Any  # what signal.getsignal returns: a callable, an int, or None


def _default_signals() -> tuple[signal.Signals, ...]:
    return (signal.SIGTERM,)


def install_hooks(
    *,
    telemetry: Telemetry | None = None,
    excepthook: bool = True,
    threads: bool = True,
    signals: Iterable[int] | None = None,
    timeout: float = 5.0,
) -> Callable[[], None]:
    """Record unhandled exceptions and deliver what is buffered when the process stops.

    Args:
        telemetry: The provider to log to and flush; the default provider if omitted.
        excepthook: Record an exception that ends the program as a ``CRITICAL``
            ``unhandled.exception`` record, then deliver what the sinks hold.
        threads: Record an exception that ends a thread as an ``ERROR``
            ``unhandled.exception`` record carrying the thread's name.
        signals: Signals on which to record a ``process.signal`` record and shut the
            provider down before the signal takes effect; ``SIGTERM`` by default, ``()``
            for none. Installed only from the main thread, as Python requires.
        timeout: Seconds a signal handler waits for that work before letting the signal
            take effect anyway.

    Returns:
        A function that restores the hooks and handlers that were in place before.
        Installing twice wraps the first installation; restore in reverse order.
    """
    from obslog.core import provider as _provider

    def target() -> Telemetry:
        return telemetry if telemetry is not None else _provider._get_default()

    restore: list[Callable[[], None]] = []

    if excepthook:
        previous_hook = sys.excepthook

        def on_unhandled(
            kind: type[BaseException], exc: BaseException, tb: TracebackType | None
        ) -> None:
            if not issubclass(kind, KeyboardInterrupt):
                with contextlib.suppress(Exception):
                    provider = target()
                    provider.get_logger("obslog.hooks").critical(
                        "unhandled.exception", error=exc.with_traceback(tb)
                    )
                    provider.flush()
            previous_hook(kind, exc, tb)

        sys.excepthook = on_unhandled

        def undo_excepthook() -> None:
            sys.excepthook = previous_hook

        restore.append(undo_excepthook)

    if threads:
        previous_thread_hook = threading.excepthook

        def on_thread_unhandled(args: threading.ExceptHookArgs) -> None:
            exc = args.exc_value
            if exc is not None and not isinstance(exc, SystemExit):
                with contextlib.suppress(Exception):
                    name = args.thread.name if args.thread is not None else None
                    target().get_logger("obslog.hooks").error(
                        "unhandled.exception",
                        error=exc.with_traceback(args.exc_traceback),
                        thread=name,
                    )
            previous_thread_hook(args)

        threading.excepthook = on_thread_unhandled

        def undo_thread_hook() -> None:
            threading.excepthook = previous_thread_hook

        restore.append(undo_thread_hook)

    chosen: tuple[int, ...] = _default_signals() if signals is None else tuple(signals)
    if chosen and threading.current_thread() is threading.main_thread():
        for number in chosen:
            restore.append(_install_signal(signal.Signals(number), target, timeout))

    def uninstall() -> None:
        """Put back what was there before :func:`install_hooks`."""
        for undo in reversed(restore):
            with contextlib.suppress(Exception):
                undo()
        restore.clear()

    return uninstall


def _install_signal(
    number: signal.Signals, target: Callable[[], Telemetry], timeout: float
) -> Callable[[], None]:
    previous: _SignalHandler = signal.getsignal(number)

    def work() -> None:
        with contextlib.suppress(Exception):
            provider = target()
            provider.get_logger("obslog.hooks").warning("process.signal", signal=number.name)
            provider.shutdown()

    def on_signal(signum: int, frame: FrameType | None) -> None:
        helper = threading.Thread(target=work, name="obslog-signal", daemon=True)
        helper.start()
        helper.join(timeout)
        # Now what would have happened without us.
        if callable(previous):
            previous(signum, frame)
        elif previous == signal.SIG_IGN:
            return
        else:  # the default action, typically ending the process
            signal.signal(number, signal.SIG_DFL)
            os.kill(os.getpid(), number)

    signal.signal(number, on_signal)

    def undo() -> None:
        if signal.getsignal(number) is on_signal:
            signal.signal(number, previous if previous is not None else signal.SIG_DFL)

    return undo
