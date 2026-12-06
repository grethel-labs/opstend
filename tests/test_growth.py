"""The growth check tells linear work from quadratic work (see growth)."""

from growth import LINEAR_AT_MOST, growth


def test_linear_work_passes_and_quadratic_work_fails():
    assert growth(lambda n: sum(range(n)), lambda n: n, 200_000) < LINEAR_AT_MOST
    quadratic = growth(lambda n: sum(i ^ j for i in range(n) for j in range(n)), lambda n: n, 150)
    assert quadratic > LINEAR_AT_MOST, quadratic
