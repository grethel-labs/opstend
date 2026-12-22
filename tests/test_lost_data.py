"""Installations an OpsTend before #579 already broke: a container made again got another
user range, and its data stayed in the old one. The health check finds it, self-
management offers a job a person approves, and the job gives the data back."""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.core.jobs import PERSON
from opstend.core.models import Service
from opstend.core.policy import Category
from opstend.selfmanage import workloads as health
from opstend.selfmanage.health import ProbeResult
from opstend.workloads import manager
from test_backups import app

LOST = {"lost": True, "known": True, "files": 1200, "bytes": 5_000_000}


class Host:
    """A host whose helper answers from a script; everything else succeeds."""

    def __init__(self, looks=None, give=None, running=True):
        self.looks = looks or {}  # volume -> answer of a full look
        self.give = give  # (code, stderr) of give_back, or None for success
        self.running = running
        self.calls: list[tuple[list[str], dict]] = []

    async def run(self, argv, **kw):
        asked = json.loads(kw.get("input_data") or b"{}")
        self.calls.append((argv, asked))
        if argv[-1] == "volume-owner":
            if asked.get("action") == "look":
                out = {
                    v: ({"lost": True} if asked.get("quick") else self.looks[v])
                    if v in self.looks else {"lost": False}
                    for v in asked["volumes"]
                }  # fmt: skip
                return Result(argv, 0, json.dumps({"volumes": out}), "")
            if asked.get("action") == "give_back" and self.give:
                return Result(argv, self.give[0], "", self.give[1])
            if asked.get("action") == "give_back":
                return Result(argv, 0, json.dumps({"volumes": {}}), "")
        return Result(argv, 0, "", "")

    def actions(self):
        return [a.get("action") for argv, a in self.calls if argv[-1] == "volume-owner"]


@pytest.fixture(autouse=True)
def fresh_looks():
    health._looked.clear()


async def test_a_failing_application_is_looked_at_and_its_lost_data_measured():
    host = Host(looks={"opstend-notes-db": LOST})
    found = await health._lost_now(app(), host)
    assert found == {"opstend-notes-db": LOST}
    assert host.actions() == ["look", "look", "look", "look"]  # quick, then full, per owner
    await health._lost_now(app(), host)
    assert host.actions().count("look") == 6, "within the hour: only the quick look again"


async def test_data_given_back_is_no_longer_reported():
    host = Host(looks={"opstend-notes-db": LOST})
    assert await health._lost_now(app(), host)
    host.looks = {}
    assert await health._lost_now(app(), host) == {}, "the quick look sees it at once"


class Runs(Host):
    """Every container of the application runs."""

    async def run(self, argv, **kw):
        from opstend.workloads.plan import container_names

        if argv[:2] == ["podman", "inspect"]:
            w = app()
            net = json.dumps({w.network_name: {"IPAddress": "10.89.0.2"}})
            lines = [f"{n}\ttrue\trunning\t0\t{net}\t" for n in container_names(w)]
            return Result(argv, 0, "\n".join(lines), "")
        return await super().run(argv, **kw)


async def test_only_a_failing_application_is_looked_at():
    async def answers(_address, _port, _test):
        return ""

    async def silent(_address, _port, _test):
        return "TimeoutError"

    host = Runs(looks={"opstend-notes-db": LOST})
    found, _ = await health.check(app(), host, {}, answers)
    assert found.result == ProbeResult.HEALTHY and found.lost == {} and host.actions() == []
    found, _ = await health.check(app(), host, {}, silent)
    assert found.result == ProbeResult.UNHEALTHY and found.lost == {"opstend-notes-db": LOST}
    stored = health.record(app(), found, None)
    assert stored.lost_data == {"opstend-notes-db": LOST}


def reconciler():
    from opstend.config import Config
    from opstend.runtime import Runtime

    return Runtime(Config(), demo=True, demo_delay=0.0).reconciler


def service(lost):
    return Service(id="wl-notes", name="Notes", workload_id="notes", lost_data=lost)


def test_lost_data_with_a_known_owner_is_offered_as_a_job_a_person_approves():
    from opstend.selfmanage.reconciler import Observations

    (p,) = [
        p
        for p in reconciler().propose(Observations(services=[service({"opstend-notes-db": LOST})]))
        if p.key == "own-data:notes"
    ]
    assert p.category == Category.DEPLOY and p.target == "workload/notes"
    (step,) = p.steps
    assert step.action == "workload.own_data"
    assert step.params == {"workload": "notes", "volumes": {"opstend-notes-db": LOST}, PERSON: True}


def test_lost_data_whose_owner_cannot_be_told_is_not_offered():
    from opstend.selfmanage.reconciler import Observations

    unknown = {"opstend-notes-db": {**LOST, "known": False}}
    proposals = reconciler().propose(Observations(services=[service(unknown)]))
    assert not [p for p in proposals if p.key == "own-data:notes"]


def test_the_preview_names_volume_and_size():
    from opstend.actions import descriptions
    from opstend.core.store import Store
    from opstend.workloads.backups import size_text

    category, describe = descriptions(Store())["workload.own_data"]
    text = describe({"workload": "notes", "volumes": {"opstend-notes-db": LOST}})
    assert category == Category.DEPLOY
    assert f"opstend-notes-db: 1200 files, {size_text(5_000_000)}" in text


async def test_the_job_stops_gives_back_starts_and_proves_writing():
    host = Host()
    await manager.give_data_back(app(), host)
    order = [
        "stop" if argv[:2] == ["podman", "stop"] else a.get("action") or argv[1]
        for argv, a in host.calls
        if argv[:2] in (["podman", "stop"], ["podman", "start"]) or argv[-1] == "volume-owner"
        or "--rm" in argv
    ]  # fmt: skip
    first_give = order.index("give_back")
    assert set(order[:first_give]) == {"stop"}, order
    assert order.count("give_back") == 2  # one per container that owns volumes
    assert "start" in order[first_give:] and order[-1] == "run", "then the write check"


async def test_a_job_that_cannot_give_the_data_back_says_why_and_starts_it_again():
    host = Host(give=(3, json.dumps({"refused": "unknown", "path": "base/1"})))
    with pytest.raises(RuntimeError, match="belongs to a user range"):
        await manager.give_data_back(app(), host)
    assert any(argv[:2] == ["podman", "start"] for argv, _ in host.calls), "started again"
