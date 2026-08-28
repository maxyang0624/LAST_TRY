"""Hard wall-clock guard for a single request.

The harness feeds one request per stdin line and scores each question on its
own, so the worst thing that can happen to a testcase is a request that never
comes back: the case is killed and *every later question in it is lost*. A
crash is just as bad. This module turns "hangs forever" into "answers this one
badly and moves on", which is always the cheaper failure.

SIGALRM is used because it interrupts the interpreter itself -- a plain thread
timer cannot stop a runaway loop inside the engine. Platforms without it (or a
call from a non-main thread) degrade to no limit rather than failing.
"""
from __future__ import annotations

import contextlib
import signal


class RequestTimeout(Exception):
    """Raised in the main thread when a request outruns its budget."""


def supported() -> bool:
    return hasattr(signal, "SIGALRM") and hasattr(signal, "setitimer")


@contextlib.contextmanager
def time_limit(seconds: float):
    """Run the block under a wall-clock budget.

    Yields a ``rearm(seconds)`` callback so a caller that only learns the real
    budget part-way through (we classify a request *after* routing it) can
    tighten or relax the remaining time without leaving the guard.
    """
    def _noop(_seconds: float) -> None:
        return None

    if not seconds or seconds <= 0 or not supported():
        yield _noop
        return

    def _fire(_signum, _frame):
        raise RequestTimeout("request exceeded its wall-clock budget")

    try:
        previous = signal.signal(signal.SIGALRM, _fire)
    except ValueError:  # not the main thread -- signals are unavailable here
        yield _noop
        return

    def rearm(remaining: float) -> None:
        signal.setitimer(signal.ITIMER_REAL, max(0.05, remaining))

    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield rearm
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
