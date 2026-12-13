from zlib import crc32

import pytest

from opstend import i18n


@pytest.fixture(autouse=True)
def english():
    token = i18n.current.set("en")
    yield
    i18n.current.reset(token)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--ci-half", type=int, choices=(1, 2), help="Run one half of the unit tests")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    # Start the multi-minute island test with the first wave of cluster workers.
    items.sort(
        key=lambda item: (
            item.name != "test_a_node_cut_off_looks_after_its_own_machine_and_reports_back"
        )
    )
    half = config.getoption("--ci-half")
    if half is not None:
        # Xdist checks the collection order on each runner. Partition by stable ID so
        # even a different order between runners cannot lose or duplicate a test.
        selected, other = [], []
        for item in items:
            bucket = 1 + (crc32(item.nodeid.encode()) % 2)
            (selected if bucket == half else other).append(item)
        config.hook.pytest_deselected(items=other)
        items[:] = selected
