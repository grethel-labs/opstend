"""The first application with volumes on a host that has no Podman yet. Podman comes with
that installation; the look for kept data runs before the plan that installs it. Missing
Podman never says "no data": the host gets Podman first, and then it is asked."""

import asyncio
import contextlib
import getpass
import tempfile
from pathlib import Path

import pytest

from opstend.adapters.runner import CommandError, Result, Runner
from opstend.agent import Agent, AgentRunner
from opstend.workloads import manager
from opstend.workloads.backups import missing_data
from opstend.workloads.models import WorkloadState
from test_backups import app
from test_failed_app import Failing, deployed
from test_failed_app import app as installed_app
from test_stopped_stays_stopped import backend_with

VOLUME = "opstend-notes-db"

# No Podman: a stand-in that cannot be started, as a program that is not there. (The tests
# may not look for the machine's own, `host_guard`.)
MISSING = "#!/nonexistent\n"

# What `prepare-containers` leaves on the host here: a `podman` that knows the volumes
# named in the file `volumes` beside it, as after an earlier installation.
FAKE_PODMAN = """#!/bin/sh
case "$2" in
  exists) grep -qx "$3" "$(dirname "$0")/volumes" 2>/dev/null || exit 1 ;;
  inspect) echo notes ;;
esac
"""


class Installs(Runner):
    """The node's runner: real programs from PATH, and a preparation that installs."""

    def __init__(self, bin_dir: Path, code: int = 0) -> None:
        super().__init__()
        self.bin, self.code, self.prepared = bin_dir, code, 0

    async def run(self, argv, **kw):
        if argv[-1] == "prepare-containers":
            self.prepared += 1
            if not self.code:
                (self.bin / "podman").write_text(FAKE_PODMAN)
            return Result(argv, self.code, "", "")
        return await super().run(argv, **kw)


@contextlib.asynccontextmanager
async def node(monkeypatch, tmp_path, code=0):
    """A real agent on a host without Podman: its own words and exit code."""
    # What the runner does to a started `podman` under OpsTend's memory order: not asked here.
    monkeypatch.setattr("opstend.adapters.runner._not_inherited", lambda pid: None)
    monkeypatch.setenv("PATH", str(tmp_path))
    (tmp_path / "podman").write_text(MISSING)
    (tmp_path / "podman").chmod(0o755)
    inside = Installs(tmp_path, code)
    with tempfile.TemporaryDirectory() as short:  # a socket's path is limited
        path = Path(short) / "a.sock"
        agent = Agent(path=path, user=getpass.getuser(), runner=inside)
        server = await asyncio.start_unix_server(agent.handle, path=str(path))
        async with server:
            yield AgentRunner(path), inside


@pytest.fixture
def shell(tmp_path, monkeypatch):
    """The fake `podman` is a shell script: `grep` and `dirname` for it, and no more."""
    for program in ("grep", "dirname"):
        (tmp_path / program).symlink_to(f"/usr/bin/{program}")
    return tmp_path


async def test_a_host_without_podman_gets_it_before_it_is_asked_for_kept_data(monkeypatch, shell):
    async with node(monkeypatch, shell) as (runner, inside):
        assert await manager.own_data(app(), runner, "a") == []
        assert inside.prepared == 1


async def test_volumes_left_behind_by_a_removed_podman_are_still_found(monkeypatch, shell):
    (shell / "volumes").write_text(VOLUME + "\n")
    async with node(monkeypatch, shell) as (runner, _inside):
        assert await manager.own_data(app(), runner, "a") == [VOLUME]


async def test_a_host_that_cannot_get_podman_is_not_read_as_no_data(monkeypatch, shell):
    async with node(monkeypatch, shell, code=1) as (runner, _inside):
        with pytest.raises(RuntimeError, match="a"):
            await manager.own_data(app(), runner, "a")


async def test_backups_and_moves_still_fail_where_podman_is_missing(monkeypatch, shell):
    """They ask `volume_exists` too: "not there" would leave a volume out of a backup
    without a word, or take data for lost."""
    async with node(monkeypatch, shell) as (runner, inside):
        with pytest.raises(CommandError) as said:
            await missing_data(app(), runner)
        assert said.value.code == 127 and "podman: not installed" in said.value.stderr
        assert inside.prepared == 0


async def test_the_first_application_with_volumes_installs_on_a_host_without_podman():
    class NoPodmanYet(Failing):
        installed = False

        async def run(self, argv, **kw):
            if argv[-1] == "prepare-containers":
                self.installed = True
            if argv[0] == "podman" and not self.installed:
                return Result(argv, 127, "", "podman: not installed")
            return await super().run(argv, **kw)

    w = installed_app()
    w.has_data, w.state = False, WorkloadState.DRAFT
    w.services[0].volumes = app().services[0].volumes
    assert w.services[0].volumes
    w.tests = []  # this fake answers no check of the application
    # An application that names no oldest Podman: for one that does, `requirements.verify`
    # installs Podman to learn its version, before the look for kept data.
    w.needs = None
    host = NoPodmanYet(w)
    host.answers = True
    doc = await deployed(w, host, fresh=True)
    assert doc["state"] == "running", doc.get("message")
    assert any(c[:2] == ["podman", "run"] for c in host.calls), "the application was started"


async def test_a_podman_that_fails_ends_the_installation_readably_and_it_can_be_tried_again():
    class Broken(Failing):
        broken = True

        async def run(self, argv, **kw):
            if self.broken and argv[:2] == ["podman", "volume"]:
                return Result(argv, 125, "", "Error: parsing /etc/containers/storage.conf: oops")
            return await super().run(argv, **kw)

    w = installed_app()
    w.has_data, w.state = False, WorkloadState.DRAFT
    w.services[0].volumes, w.tests, w.needs = app().services[0].volumes, [], None
    host = Broken(w)
    host.answers = True
    backend, store = backend_with(w, host)
    with pytest.raises(RuntimeError):
        await backend.call("workload.deploy", {"workload": w.id, "host": "linux:a", "fresh": True})
    doc = store.get("workload", w.id)
    assert doc["state"] == "failed" and doc["never_held_data"] and not doc["has_data"]
    assert doc["message"].startswith("Podman on a ") and "storage.conf" not in doc["message"]

    host.broken = False
    await backend.call("workload.deploy", {"workload": w.id, "host": "linux:a", "fresh": True})
    doc = store.get("workload", w.id)
    assert doc["state"] == "running" and not doc.get("kept_volumes")
