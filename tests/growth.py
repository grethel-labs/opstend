"""How much work a function does, and how that grows with its input.

Wall-clock time on a shared CI machine running tests in parallel measures the waiting
as much as the work: a check that took 1 ms here once took 0.74 s there. So these
helpers count CPU time of this process only, the best of several runs, and compare two
input sizes: linear work grows with the input, work that crawls on hostile input grows
with its square or worse.
"""

import gc
import time
from collections.abc import Callable
from typing import Any

# For an input four times as large: linear work takes about four times as long,
# quadratic about sixteen times. Twice linear leaves room for noise and still fails
# anything quadratic.
FACTOR = 4
LINEAR_AT_MOST = 8.0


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


def growth(
    fn: Callable[[Any], Any], make: Callable[[int], Any], size: int, rounds: int = 4
) -> float:
    """How many times as long `fn` works on an input `FACTOR` times as large as
    `make(size)`. Choose `size` so that the small input takes a few milliseconds.

    Noise (memory allocation, a busy neighbour) only ever makes a run slower, never
    hides work. A slowed run of the large input makes work look worse, one of the small
    input makes it look better (#462). So each input keeps its own fastest run over all
    rounds, and their ratio stays near `FACTOR` for linear work and near `FACTOR ** 2`
    for quadratic work, whichever side a disturbance hits.
    """
    small, large = make(size), make(size * FACTOR)
    fast_small = fast_large = float("inf")
    for _ in range(rounds):
        fast_large = min(fast_large, cpu_seconds(lambda: fn(large)))
        fast_small = min(fast_small, cpu_seconds(lambda: fn(small)))
    return fast_large / max(fast_small, 1e-6)
