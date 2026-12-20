"""The growth check tells linear work from quadratic work (see growth)."""

from growth import LINEAR_AT_MOST, growth


def test_linear_work_passes_and_quadratic_work_fails():
    assert growth(lambda n: sum(range(n)), lambda n: n, 200_000) < LINEAR_AT_MOST
    quadratic = growth(lambda n: sum(i ^ j for i in range(n) for j in range(n)), lambda n: n, 150)
    assert quadratic > LINEAR_AT_MOST, quadratic


def test_a_noisy_round_does_not_fail_linear_work():
    """Regression (#265): the linear reply parser measured 8.98 once on Python 3.15 in CI."""
    calls = {"large": 0}

    def work(n):
        extra = 1
        if n > 100_000:
            calls["large"] += 1
            # The first round of large runs is disturbed, as by a busy neighbour.
            extra = 20 if calls["large"] <= 5 else 1
        return sum(range(n * extra))

    assert growth(work, lambda n: n, 50_000) < LINEAR_AT_MOST


def test_a_noisy_small_round_does_not_pass_quadratic_work():
    """Regression (#462): quadratic work measured 7.79 once on a busy host, because a
    disturbed run of the small input made the ratio look linear."""
    calls = {"small": 0}

    def work(n):
        extra = 1
        if n < 300:
            calls["small"] += 1
            # The first round of small runs is disturbed, as by a busy neighbour.
            extra = 3 if calls["small"] <= 5 else 1
        return sum(i ^ j for i in range(n * extra) for j in range(n))

    assert growth(work, lambda n: n, 150) > LINEAR_AT_MOST
