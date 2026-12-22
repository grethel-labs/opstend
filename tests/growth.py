"""How much work a function does, and how that grows with its input.

Wall-clock time on a shared CI machine running tests in parallel measures the waiting
as much as the work: a check that took 1 ms here once took 0.74 s there. So these
helpers count CPU time of this process only, the best of several runs, and measure
five input sizes: linear work grows like the input (exponent 1), work that crawls on
hostile input grows with its square (exponent 2) or worse.

The exponent is the median slope of the line through every pair of sizes (log-log). A
busy neighbour or cache contention can slow one size for good (#535, #467: a large
input measured far too slow in every run); that spoils at most four of the ten
pairs, so the median stays where the real growth is. Quadratic work still shows an
exponent near 2, far above the limit.
"""

import gc
import math
import time
from collections.abc import Callable
from functools import partial
from typing import Any

# Each size is twice the one before. Linear work then has the exponent 1, quadratic work 2;
# 1.5 sits in the middle and leaves room for noise.
STEPS = 5
LINEAR_AT_MOST = 1.5


def cpu_seconds(work: Callable[[], Any], repeat: int = 5) -> float:
    """CPU time of the fastest of `repeat` runs of `work`."""
    best = float("inf")
    # A collection that happens to fall into one run is not work of `work`.
    enabled = gc.isenabled()
    gc.disable()
    try:
        for _ in range(repeat):
            started = time.process_time()
            work()
            best = min(best, time.process_time() - started)
    finally:
        if enabled:
            gc.enable()
    return best


def exponent(
    fn: Callable[[Any], Any], make: Callable[[int], Any], size: int, rounds: int = 3
) -> float:
    """The exponent with which the work of `fn` grows with its input: how many times as
    long it works on `make(size * 2 ** k)` for k = 0 to 4, as a power of the size.
    Choose `size` so that the smallest input takes a fraction of a millisecond or more.

    Noise (memory allocation, a busy neighbour) only ever makes a run slower, never
    hides work. So each input keeps its own fastest run over all rounds (rounds go over
    all sizes in turn, so a quiet spell reaches every size), and the median of the slopes
    between all pairs of sizes ignores one size that stayed slow for good.
    """
    sizes = [size * 2**k for k in range(STEPS)]
    inputs = [make(n) for n in sizes]
    fastest = [float("inf")] * STEPS
    for _ in range(rounds):
        for i, value in enumerate(inputs):
            fastest[i] = min(fastest[i], cpu_seconds(partial(fn, value)))
    return median_slope(sizes, fastest)


def median_slope(sizes: list[int], seconds: list[float]) -> float:
    """The median of the log-log slopes between every pair of sizes (Theil-Sen)."""
    # A clock tick is about a microsecond; below it the time says nothing.
    logs = [(math.log(n), math.log(max(t, 1e-6))) for n, t in zip(sizes, seconds, strict=True)]
    slopes = sorted(
        (y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(logs) for (x2, y2) in logs[i + 1 :]
    )
    middle = len(slopes) // 2
    return slopes[middle] if len(slopes) % 2 else (slopes[middle - 1] + slopes[middle]) / 2
