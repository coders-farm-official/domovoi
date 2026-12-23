"""Timing hostile input without depending on how fast the machine is.

A reader that is linear takes about 4 times as long on 4 times the input,
one that is quadratic about 16 times. :func:`assert_linear` checks that
ratio, and holds the full-size run to a budget with headroom for a slow
shared CI runner (a linear reader here runs in about a second at most
there; the quadratic ones this guards against took minutes or more).
"""

from __future__ import annotations

import time
from typing import Any, Callable

BUDGET_SEC = 3.0
#: The full run may take this many times the quarter-size run, ...
MAX_GROWTH = 10
#: ... plus this, so two tiny timings aren't compared by their noise.
NOISE_SEC = 0.3


def _took(fn: Callable[..., Any], args: tuple) -> float:
    t0 = time.perf_counter()
    fn(*args)
    return time.perf_counter() - t0


def assert_linear(fn: Callable[..., Any], make: Callable[[int], tuple], size: int) -> None:
    """``fn(*make(size))`` is quick, and grows no worse than about linearly
    from ``make(size // 4)``. The quarter goes first, so a reader that has
    turned quadratic fails there instead of running for an hour."""
    what = getattr(fn, "__name__", "it")
    small = _took(fn, make(size // 4))
    assert small < BUDGET_SEC, f"{what} took {small:.2f}s on a quarter of {size}"
    args = make(size)
    limit = min(BUDGET_SEC, MAX_GROWTH * small + NOISE_SEC)
    took = _took(fn, args)
    if took >= limit:  # one more go: a shared runner can stall any single run
        took = min(took, _took(fn, args))
    assert took < limit, f"{what} took {took:.2f}s on {size} and {small:.2f}s on a quarter of it"
