"""Timing hostile input without depending on how fast or busy the machine is.

A reader that is linear takes about 4 times as long on 4 times the input,
one that is quadratic about 16 times. :func:`assert_linear` checks that
ratio. It counts this thread's CPU time, not the clock (a runner busy with
the other test workers doesn't count), with the collector off, and compares
the best of several runs of each size, measured in turn: noise only ever
adds time, so the best runs come close to what the work costs.

A budget also holds the full-size run: a linear reader here takes about a
second of CPU at most; the quadratic ones this guards against took minutes
or more.
"""

from __future__ import annotations

import gc
import time
from typing import Any, Callable

BUDGET_SEC = 5.0
#: The full run may take this many times the quarter-size run, ...
MAX_GROWTH = 10
#: ... plus this, so two tiny timings aren't compared by their noise.
NOISE_SEC = 0.3
#: Runs of each size before a reader is called too slow.
TRIES = 5


def _took(fn: Callable[..., Any], args: tuple) -> float:
    was_on = gc.isenabled()
    gc.disable()
    try:
        t0 = time.thread_time()
        fn(*args)
        return time.thread_time() - t0
    finally:
        if was_on:
            gc.enable()


def assert_linear(fn: Callable[..., Any], make: Callable[[int], tuple], size: int) -> None:
    """``fn(*make(size))`` is quick, and grows no worse than about linearly
    from ``make(size // 4)``. The quarter goes first, so a reader that has
    turned quadratic fails there instead of running for an hour."""
    what = getattr(fn, "__name__", "it")
    quarter = make(size // 4)
    small = _took(fn, quarter)
    assert small < BUDGET_SEC, f"{what} took {small:.2f}s on a quarter of {size}"
    args = make(size)
    took = _took(fn, args)
    for _ in range(TRIES - 1):
        if took < min(BUDGET_SEC, MAX_GROWTH * small + NOISE_SEC):
            return
        small = min(small, _took(fn, quarter))
        took = min(took, _took(fn, args))
    assert took < min(BUDGET_SEC, MAX_GROWTH * small + NOISE_SEC), \
        f"{what} took {took:.2f}s of CPU on {size} and {small:.2f}s on a quarter of it"
