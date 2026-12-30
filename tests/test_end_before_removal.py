"""Before an application goes and its data stays, it ends by itself: in order, in its time."""

from __future__ import annotations

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.workloads import manager
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND, Command

KILLED = 137


class Host(Runner):
    """Containers that run until they are stopped; `ends` says with which exit code."""

    def __init__(self, names, ends=None, asked=10, knows=True):
        super().__init__()
        self.up = dict.fromkeys(names, True)
        self.ends, self.asked, self.knows = ends or {}, asked, knows
        self.did: list[str] = []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        line = " ".join(argv)
        if argv[:2] == ["podman", "inspect"]:
            if "StopTimeout" in line:
                return Result(argv, 0, f"{self.asked}\n" * len(argv[4:]), "")
            if not self.knows:
                return Result(argv, 124, "", "timeout")
            out = [self.state(n) for n in argv[4:] if n in self.up]
            return Result(argv, 0, "\n".join(out), "")
        if argv[:2] == ["podman", "stop"]:
            for name in argv[4:]:
                self.up[name] = False
        self.did.append(line)
        return Result(argv, 0, "", "")

    def state(self, name):
        up = self.up[name]
        code = 0 if up else self.ends.get(name, 143)
        said = "running" if up else "exited"
        return f"{name}\t{str(up).lower()}\t{said}\t0\t{{}}\t0s\t2026-01-01\t{code}\tfalse"


def wiki(**extra):
    port = {"container": 80, "exposure": "lan"}
    web = {"name": "web", "image": "docker.io/library/web:1", "ports": [port], "depends_on": ["db"]}
    db = {
        "name": "db",
        "image": "docker.io/library/db:1",
        "volumes": [{"name": "data", "path": "/data"}],
    }
    doc = {"id": "wiki", "name": "Wiki", "host_id": "linux:a", "services": [web, db], "tests": []}
    return Workload.model_validate({**doc, **extra})


NAMES = ["wiki-db", "wiki-web", "wiki-in-80"]


async def test_the_database_ends_last_and_only_then_something_is_removed():
    host = Host(NAMES)
    assert await manager.remove(wiki(), host, purge=False) == []
    assert host.did[:3] == [
        "podman stop --time 5 wiki-in-80",
        "podman stop --time 30 wiki-web",
        "podman stop --time 30 wiki-db",
    ]
    assert any("podman rm" in line and line.endswith("wiki-db") for line in host.did[3:])
    assert not any("volume rm" in line for line in host.did)


async def test_each_gets_the_longer_time_it_asks_for():
    host = Host(NAMES, asked=120)
    await manager.remove(wiki(), host, purge=False)
    assert "podman stop --time 120 wiki-db" in host.did


async def test_nothing_is_waited_for_when_the_data_goes_too():
    host = Host(NAMES)
    await manager.remove(wiki(), host, purge=True)
    assert not any("podman stop" in line for line in host.did)


async def test_what_was_killed_is_said_but_not_a_forwarder():
    host = Host(NAMES, ends={"wiki-db": KILLED, "wiki-in-80": KILLED})
    assert await manager.remove(wiki(), host, purge=False) == ["wiki-db"]
    assert "wiki-db" in manager.killed_text(["wiki-db"])


async def test_what_did_not_run_is_neither_stopped_nor_called_killed():
    host = Host(NAMES, ends={"wiki-db": KILLED})
    host.up["wiki-db"] = False
    assert await manager.remove(wiki(), host, purge=False) == []
    assert not any("podman stop" in line and "wiki-db" in line for line in host.did)


async def test_where_nobody_can_say_what_runs_each_is_told_to_stop():
    host = Host(NAMES, knows=False)
    assert await manager.remove(wiki(), host, purge=False) == []
    assert len([line for line in host.did if "podman stop" in line]) == 3


@pytest.mark.parametrize("networks", [0, 2])
async def test_the_rules_are_rebuilt_once_after_an_undone_plan_took_its_networks(networks):
    host = Host([])
    before = manager._Before()
    done = [
        Command(
            ["podman", "network", "create", f"n{i}"], "", undo=["podman", "network", "rm", f"n{i}"]
        )
        for i in range(networks)
    ]
    await manager._undo(done, host, before)
    rebuilt = [i for i, line in enumerate(host.did) if line == f"{OPSTEND} isolate"]
    assert rebuilt == ([networks] if networks else [])
