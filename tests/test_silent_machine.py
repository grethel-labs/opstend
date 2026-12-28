"""A move waits five minutes for a virtual machine that does not answer, not as long as its
slowest command may take: the server that made it can switch it off."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from opstend.core.store import Store
from opstend.workloads import comeback, guests, silent_machine

GUEST = {
    "server": "node-pve", "pve_node": "pve", "vmid": 101, "name": "vm-web",
    "mac": "bc:24:11:00:00:01", "address": "10.0.0.9", "node": "node-vm", "host": "linux:vm",
    "kind": "proxmox-vm",
}  # fmt: skip
NOTES = "A service's own VM, made and run by OpsTend.; application web; fleet f\nJob: j1"


def doc(runtime, host, volumes=(), **more):
    service = {"name": "app", "image": "docker.io/library/nginx:1", "volumes": list(volumes)}
    return {"id": "web", "name": "Web", "state": "running", "host_id": host,
            "runtime": runtime, "services": [service], **more}  # fmt: skip


class Fleet:
    """The leader's view: the job held, the new machine silent, the server's API."""

    def __init__(self, *, volumes=(), answers=False, notes=NOTES, name="vm-web", stays=False):
        self.store, self.silent_since, self.calls = Store(":memory:"), {}, []
        self.status, self.stays = "running", stays
        self.config = {"name": name, "tags": "opstend-vm", "description": notes}
        before = doc("proxmox-lxc", "linux:pve", volumes)
        after = doc("proxmox-vm", "linux:vm", volumes, guest=GUEST)
        mark = comeback.Mark(
            id="web", job="j1", host_id="linux:pve", before=before, after=after, was_running=True,
            runtime_change=True, since=datetime.now(UTC).isoformat(),
        )  # fmt: skip
        self.store.put(comeback.RUNTIME, "web", mark.model_dump(mode="json"))
        self.forgotten = []

        async def answered(job_id, node):
            return answers

        async def forget(job_id, node):
            self.forgotten.append(node)

        self.engine = SimpleNamespace(answers=answered, forget_machine=forget)

    async def write(self, command):
        self.store.apply(command)

    async def get(self, path):
        if path.endswith("/config"):
            return self.config
        return {"status": self.status}

    async def put(self, path, **kw):
        self.calls.append(("put", path, kw))

    async def post(self, path, **kw):
        self.calls.append(("post", path, kw))
        if not self.stays:
            self.status = "stopped"

    async def wait_task(self, *_):
        return None

    def mark(self):
        return comeback.Mark.model_validate(self.store.get(comeback.RUNTIME, "web"))


@pytest.fixture(autouse=True)
def api(monkeypatch):
    monkeypatch.setattr(guests, "_any_adapter", lambda rt, guest: rt)
    monkeypatch.setattr(guests, "also_on", lambda rt, w, guest: [])


JOB = SimpleNamespace(id="j1")


def later(fleet):
    fleet.silent_since["j1"] = datetime.now(UTC) - timedelta(seconds=silent_machine.WAIT_S + 1)


async def test_at_first_it_only_says_when_it_will_act():
    fleet = Fleet()
    said = await silent_machine.tend(fleet, JOB)
    due = fleet.silent_since["j1"] + timedelta(seconds=silent_machine.WAIT_S)
    assert f"{due:%H:%M} UTC" in said and "switches it off" in said
    assert fleet.calls == [] and fleet.forgotten == []


async def test_after_the_wait_the_server_switches_it_off_and_it_stays_off():
    fleet = Fleet()
    later(fleet)
    assert await silent_machine.tend(fleet, JOB) is None
    assert [c[1].rsplit("/", 1)[1] for c in fleet.calls] == ["config", "shutdown"]
    assert fleet.calls[0][2] == {"onboot": 0}
    assert fleet.forgotten == ["node-vm"] and fleet.mark().off


@pytest.mark.parametrize(
    "found",
    [
        {"name": "other"},
        {"notes": NOTES.replace("application web", "application web2")},
        {"notes": NOTES.replace("Job: j1", "Job: j12")},
        {"stays": True},
    ],
    ids=["another name", "another application", "another job", "still runs"],
)
async def test_nothing_is_taken_for_off_that_is_not_shown_to_be(found):
    fleet = Fleet(**found)
    later(fleet)
    assert "could not switch it off" in await silent_machine.tend(fleet, JOB)
    assert fleet.forgotten == [] and not fleet.mark().off
    if "stays" not in found:
        assert fleet.calls == []


async def test_one_with_data_is_not_switched_off_a_person_is_asked():
    fleet = Fleet(volumes=[{"name": "data", "path": "/var/lib/web"}])
    assert "asks you" in await silent_machine.tend(fleet, JOB)
    later(fleet)
    assert await silent_machine.tend(fleet, JOB) is None
    assert fleet.calls == [] and fleet.forgotten == ["node-vm"] and not fleet.mark().off


async def test_a_machine_that_answers_is_left_to_its_commands():
    fleet = Fleet(answers=True)
    later(fleet)
    assert await silent_machine.tend(fleet, JOB) is None
    assert fleet.calls == [] and fleet.forgotten == [] and not fleet.silent_since


async def test_one_that_answers_again_at_the_last_moment_is_left_running():
    fleet = Fleet()
    said = iter([False, True])

    async def answered(job_id, node):
        return next(said)

    fleet.engine.answers = answered
    later(fleet)
    assert await silent_machine.tend(fleet, JOB) is None
    assert fleet.calls == [] and fleet.forgotten == [] and not fleet.mark().off
