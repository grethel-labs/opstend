"""The growth check tells linear work from quadratic work (see growth)."""

import pytest

from growth import LINEAR_AT_MOST, exponent, median_slope

LINEAR = 100_000
QUADRATIC = 40


def linear(n):
    return sum(range(n))


def quadratic(n):
    return sum(i ^ j for i in range(n) for j in range(n))


def test_linear_work_passes_and_quadratic_work_fails():
    assert exponent(linear, lambda n: n, LINEAR) < LINEAR_AT_MOST
    measured = exponent(quadratic, lambda n: n, QUADRATIC)
    assert measured > LINEAR_AT_MOST, measured


def test_the_exponent_comes_from_the_times_not_from_one_pair():
    """Exact numbers, no clock: times that grow like n, n squared and n cubed."""
    sizes = [100, 200, 400, 800, 1600]
    assert median_slope(sizes, [n * 1e-6 for n in sizes]) == pytest.approx(1)
    assert median_slope(sizes, [n * n * 1e-9 for n in sizes]) == pytest.approx(2)
    assert median_slope(sizes, [n**3 * 1e-12 for n in sizes]) == pytest.approx(3)


@pytest.mark.parametrize("slow", range(5))
def test_one_size_that_stays_slow_does_not_fail_linear_work(slow):
    """Regression (#535, #467): one input measured far too slow in every run (cache and
    memory contention between test workers). Whichever size it hits, linear work passes."""
    sizes = [100 * 2**k for k in range(5)]
    seconds = [n * 1e-6 for n in sizes]
    seconds[slow] *= 6
    assert median_slope(sizes, seconds) < LINEAR_AT_MOST


@pytest.mark.parametrize("slow", range(5))
def test_one_size_that_stays_slow_does_not_hide_quadratic_work(slow):
    """The other way round: a slowed size makes quadratic work look neither linear nor
    better than it is, whichever size it hits."""
    sizes = [100 * 2**k for k in range(5)]
    seconds = [n * n * 1e-9 for n in sizes]
    seconds[slow] *= 6
    assert median_slope(sizes, seconds) > LINEAR_AT_MOST


def test_a_noisy_small_size_does_not_pass_quadratic_work():
    """Regression (#462): a disturbed run of the small input made quadratic work look
    linear. Here every run of the smallest input does three times the work."""

    def work(n):
        return quadratic(n * 3 if n == QUADRATIC else n)

    assert exponent(work, lambda n: n, QUADRATIC) > LINEAR_AT_MOST


def test_a_noisy_large_size_does_not_fail_linear_work():
    """Regression (#265): the linear reply parser measured too slow once on Python 3.15
    in CI. Here every run of the largest input does ten times the work."""
    base = 20_000
    largest = base * 2**4

    def work(n):
        return sum(range(n * 10 if n == largest else n))

    assert exponent(work, lambda n: n, base) < LINEAR_AT_MOST
