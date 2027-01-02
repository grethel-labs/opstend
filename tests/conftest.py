import atexit
import shutil
import tempfile
from pathlib import Path
from zlib import crc32

import pytest

import host_guard

# Before any test module is loaded: no test reaches an OpsTend installed on this host (#747).
_host = Path(tempfile.mkdtemp(prefix="opstend-test-host-"))
atexit.register(shutil.rmtree, _host, ignore_errors=True)
host_guard.watch()
host_guard.redirect(_host)

from opstend import i18n  # noqa: E402
from quiet_window import close_default_window  # noqa: E402

close_default_window()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    """An integration test works on a real host, from the first fixture of its module to
    the last one taken down."""
    before = host_guard.real_host
    host_guard.real_host = any(item.get_closest_marker(m) for m in host_guard.REAL_HOST_MARKS)
    try:
        return (yield)
    finally:
        host_guard.real_host = before


@pytest.fixture(autouse=True)
def not_the_installed_opstend():
    """Fails the test that reached for the installation or started a program of the machine
    (see host_guard.py for what counts). An access from a thread that outlives its test is
    reported by the next one."""
    yield
    if host_guard.reached:
        found = sorted(set(host_guard.reached))
        host_guard.reached.clear()
        pytest.fail(
            "the test reached the installed OpsTend or the machine's programs:\n" + "\n".join(found)
        )


@pytest.fixture(autouse=True)
def english():
    token = i18n.current.set("en")
    yield
    i18n.current.reset(token)


@pytest.fixture(autouse=True)
def unbound_model_table():
    """Each test reads the model table of its own runtime, never one a test before made."""
    from opstend import model_table

    model_table.bind(None)
    yield
    model_table.bind(None)


@pytest.fixture(autouse=True)
def no_release_downloads(request, monkeypatch):
    """The scan reads the signed SBOMs of running versions from GitHub; tests never do.
    test_release_coverage.py gives its own files."""
    if request.module.__name__ != "test_release_coverage":
        from opstend.security import release

        monkeypatch.setattr(release, "verified_sboms", lambda version, get: [])


@pytest.fixture(autouse=True)
def no_release_lookup_for_new_nodes(monkeypatch):
    """The command for a new node asks GitHub whether the fleet's version is released;
    tests never do."""
    from opstend.updates import releases

    monkeypatch.setattr(releases, "join_release", lambda version, client=None: (version, False))


@pytest.fixture(autouse=True)
def no_package_manager_of_this_machine(monkeypatch):
    """Preparing a computer takes its lock and looks whether it installs something; a test
    has neither /run nor this machine's package manager (test_one_preparation.py)."""
    from opstend.workloads import hostprep

    # No tmp_path here: tests decide by whether they asked for one (test_entry_trust.py).
    monkeypatch.setattr(hostprep, "PREPARE_LOCK", Path("/dev/null/packages.lock"))
    monkeypatch.setattr(hostprep, "in_use", lambda: False)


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


@pytest.fixture(autouse=True)
def storage_answers(request, monkeypatch):
    """Before it copies, a node asks whether the location's server answers; the made-up
    addresses of the tests do not. test_outside_unreachable.py asks for itself."""
    if request.module.__name__.rsplit(".", 1)[-1] != "test_outside_unreachable":
        from opstend.workloads import offsite

        monkeypatch.setattr(offsite, "_must_answer", lambda target: None)


@pytest.fixture(autouse=True)
def no_proxmox_rules(monkeypatch):
    """The machine the tests run on may be a Proxmox host: its firewall stays out of it."""
    from opstend.workloads import container_dns

    monkeypatch.setattr(container_dns, "PVE", Path("/dev/null/pve"))


@pytest.fixture(autouse=True)
def one_loop_per_node(monkeypatch):
    """A node's writes come from the loop it runs on, as in OpsTend: one loop, one thread.
    A test that writes from another loop while the node runs in a TestClient thread can
    lose its write: the heartbeat there may apply the entry before the writer listens, and
    the write waits out its timeout (#457). Such a test fails here at once instead."""
    import asyncio

    from opstend.cluster.consensus import RaftNode

    run, propose = RaftNode.run, RaftNode.propose

    async def running(self, *args, **kwargs):
        self._test_loop = asyncio.get_running_loop()
        return await run(self, *args, **kwargs)

    async def proposing(self, *args, **kwargs):
        own = getattr(self, "_test_loop", None)
        here = asyncio.get_running_loop()
        if own is not None and own is not here and own.is_running():
            raise AssertionError(
                "a write from another event loop than the node runs on: start the runtime "
                "on the test's loop, or call through client.portal (#457)"
            )
        return await propose(self, *args, **kwargs)

    monkeypatch.setattr(RaftNode, "run", running)
    monkeypatch.setattr(RaftNode, "propose", proposing)


@pytest.fixture(autouse=True)
def one_portal_per_app(monkeypatch):
    """A second TestClient on an app that already runs (another signed-in person, or the
    service started again on the same node) sends its requests through the running
    client's loop, not through a loop of its own per request: the node runs on one loop
    (see `one_loop_per_node`)."""
    import contextlib

    from starlette.testclient import TestClient

    live: dict[int, object] = {}
    enter, leave, factory = TestClient.__enter__, TestClient.__exit__, TestClient._portal_factory

    def entering(self):
        client = enter(self)
        live.setdefault(id(self.app), self.portal)
        return client

    def leaving(self, *exc):
        if live.get(id(self.app)) is self.portal:
            del live[id(self.app)]
        return leave(self, *exc)

    @contextlib.contextmanager
    def portal_factory(self):
        running = None
        if self.portal is None:
            # The same app, or else the one running app (a restarted service on its node).
            running = live.get(id(self.app)) or (
                next(iter(live.values())) if len(live) == 1 else None
            )
        if running is not None:
            yield running
        else:
            with factory(self) as portal:
                yield portal

    monkeypatch.setattr(TestClient, "__enter__", entering)
    monkeypatch.setattr(TestClient, "__exit__", leaving)
    monkeypatch.setattr(TestClient, "_portal_factory", portal_factory)


@pytest.fixture(autouse=True)
def vm_locks_of_the_test(tmp_path_factory, monkeypatch):
    """The server's command locks under /run; a test has none."""
    from opstend.proxmox import guest_vm

    monkeypatch.setattr(guest_vm, "LOCKS", tmp_path_factory.mktemp("guest-vm"))
