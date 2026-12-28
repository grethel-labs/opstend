"""A restart says what it waits for and why it is not done (#978); a Proxmox server is
one computer under both its identifiers (#987); and a restart that takes the majority of
the controllers down with its virtual machines is said, and approved by a person.
"""

from types import SimpleNamespace

import pytest

from opstend import actions, hostpower, packages
from opstend.adapters.runner import Result
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    Explained,
    Job,
    JobState,
    Step,
    StepState,
    Untouched,
    needs_a_person,
)
from test_quorum_guests import Backend, fleet

PVE, ALIAS = "linux:pve", "pve:x:node:pve"
CANNOT = "cannot be checked"
UNTIL = "OpsTend can change nothing"


class Pve:
    def __init__(self) -> None:
        self.posted: list[str] = []

    async def get(self, path):
        return {"uptime": 5000}

    async def post(self, path, **body):
        self.posted.append(path)


class Machine:
    """OpsTend on a computer: `up` False is one that does not answer."""

    def __init__(self) -> None:
        self.up = True
        self.boot = "boot-1"
        self.ran: list[list[str]] = []
        self.runner = self

    async def detect(self):
        if not self.up:
            raise OSError("down")
        return SimpleNamespace(init="systemd")

    async def run(self, argv, **_how):
        if not self.up:
            raise OSError("down")
        if argv[:1] == ["cat"]:
            return Result(argv, 0, self.boot, "")
        self.ran.append(argv)
        return Result(argv, 0, "", "")


def server(third: str = "healthy"):
    """The fleet of `test_quorum_guests`, with OpsTend on the Proxmox server, too."""
    store = fleet(third)
    store.put("node", "p", {"id": "p", "host_id": PVE, "state": "healthy"})
    machine, pve = Machine(), Pve()
    backend = actions.LiveBackend(store, {"pve:x:": pve}, {}, {PVE: machine})
    backend.reboot_patience = 0.02
    said: list[tuple[str, str]] = []

    async def write(change):
        store.apply(change)

    async def progress(job, text):
        said.append((job, text))

    backend.write, backend.progress = write, progress
    return SimpleNamespace(store=store, backend=backend, machine=machine, pve=pve, said=said)


def preview_of(store, host):
    registry = ActionRegistry()
    actions.register(registry, store, Backend())  # type: ignore[arg-type]
    return registry.get("host.reboot").preview({"host": host}, None)


@pytest.mark.parametrize("host", [PVE, ALIAS])
async def test_under_both_names_opstend_there_restarts_it(host):
    s = server()
    await s.backend._reboot({"host": host, "job": "j"})
    assert s.machine.ran == [["systemctl", "--no-block", "reboot"]]
    assert s.pve.posted == []
    assert s.store.get(hostpower.KIND, PVE)["job"] == "j"


async def test_under_the_proxmox_name_a_running_installation_is_still_refused(monkeypatch):
    s = server()

    async def busy(*_args, **_how):
        raise packages.Busy({"holder": "apt"})

    async def boot(_runner):
        return "boot-1"

    monkeypatch.setattr(s.machine, "run", busy)
    monkeypatch.setattr(hostpower, "boot_id", boot)
    with pytest.raises(Untouched):
        await s.backend._reboot({"host": ALIAS, "job": "j"})
    assert s.pve.posted == []


async def test_when_opstend_there_does_not_answer_proxmox_restarts_it():
    s = server()
    s.machine.up = False
    result = await s.backend._reboot({"host": ALIAS, "job": "j"})
    assert s.pve.posted == ["/nodes/pve/status"] and result["pve"] == ALIAS
    assert await s.backend._reboot({"host": ALIAS, "job": "j"}) == result  # asked once
    assert len(s.pve.posted) == 1


async def test_the_preview_says_when_installations_cannot_be_checked():
    s = server()
    assert CANNOT not in str(await preview_of(s.store, ALIAS))
    assert CANNOT not in str(await preview_of(s.store, PVE))
    s.store.put("node", "p", {"id": "p", "host_id": PVE, "state": "down"})
    assert CANNOT in str(await preview_of(s.store, ALIAS))


@pytest.mark.parametrize(
    ("up", "boot", "node", "said"),
    [
        (False, "boot-1", "healthy", "does not answer"),
        (True, "boot-1", "healthy", "still runs the same start"),
        (True, "boot-2", "down", "had not reported again"),
    ],
)
async def test_a_restart_that_is_not_done_says_why_and_until_when(up, boot, node, said):
    s = server()
    result = await s.backend._reboot({"host": PVE, "job": "j"})
    s.machine.up, s.machine.boot = up, boot
    s.store.put("node", "p", {"id": "p", "host_id": PVE, "state": node})
    with pytest.raises(Explained, match=said):
        await s.backend.verify("host.reboot", {"host": PVE}, result)
    [(job, waiting)] = s.said
    assert job == "j" and waiting.startswith("Waiting until ") and "for pve to come back" in waiting


async def test_a_job_carried_on_waits_only_for_what_is_left():
    s = server()
    result = await s.backend._reboot({"host": PVE, "job": "j"})
    s.backend.reboot_patience = 60
    record = s.store.get(hostpower.KIND, PVE)
    s.store.put(hostpower.KIND, PVE, {**record, "at": record["at"] - 120})
    with pytest.raises(Explained, match="still runs the same start"):
        await s.backend.verify("host.reboot", {"host": PVE}, result)


def test_controllers_on_the_server_are_said_and_a_person_approves():
    job = Job.model_construct(steps=[Step(action="host.reboot", params={"host": PVE})])
    enough = fleet("healthy")
    assert hostpower.controllers_inside(enough, PVE, ["a", "b", "c"]) == []
    assert not needs_a_person(job, enough)
    short = fleet("down")
    for host in (PVE, ALIAS):
        assert hostpower.controllers_inside(short, host, ["a", "b", "c"]) == ["a"]
    assert needs_a_person(job, short) and not needs_a_person(job)


async def test_the_preview_names_those_controllers():
    assert UNTIL not in str(await preview_of(fleet("healthy"), PVE))
    text = str(await preview_of(fleet("down"), PVE))
    assert UNTIL in text and ": a" in text


def test_a_computer_inside_a_virtual_machine_counts_with_it():
    """The controller `a` is a computer in the virtual machine; so is one inside it."""
    store = fleet("down")
    a = store.get("host", "linux:a")
    store.put("host", "linux:a", {**a, "facts": {"proxmox": "9"}})
    store.put("guest", "pve:y/2", {
        "id": "pve:y/2", "host_id": "linux:a", "kind": "vm", "native_id": "2",
        "name": "inner", "nics": [{"name": "net0", "mac": "bb"}],
    })  # fmt: skip
    assert hostpower.hosts_in(store, "pve:x/1") == {"linux:a", "linux:b"}


@pytest.mark.parametrize("host", [PVE, ALIAS])
async def test_a_new_leader_waits_on_without_asking_the_computer_that_is_down(host, monkeypatch):
    """The computer that restarts cannot be asked what still runs on it, and need not be:
    the restart was the command. Found live: the leader restarted itself and stayed off."""
    s = server()
    registry = ActionRegistry()
    actions.register(registry, s.store, s.backend)
    engine = Engine(s.store, AuditLog(), registry)

    async def cannot_be_asked(job, **_how):
        return True

    monkeypatch.setattr(engine, "still_running", cannot_be_asked)
    step = Step(action="host.reboot", params={"host": host}, state=StepState.RUNNING)
    job = Job(title="t", category="host", target=f"host/{host}", steps=[step])
    job.state = JobState.VERIFYING
    s.store.put("job", job.id, job)
    assert await engine.hold(job.id), "no restart was sent yet: as for every job"
    await s.backend._reboot({"host": host, "job": job.id})
    assert not await engine.hold(job.id)
    job.ended_by = "admin"
    s.store.put("job", job.id, job)
    assert await engine.hold(job.id), "ended by a person: as for every job"
