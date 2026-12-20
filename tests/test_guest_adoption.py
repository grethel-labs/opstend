"""Taking a Proxmox guest OpsTend did not make into the fleet."""

from __future__ import annotations

import pytest

from opstend.onboarding import guests
from opstend.onboarding.tasks import Progress, Task

PUBLIC = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAA" + "B" * 44


def guest(**kw):
    return {
        "id": "pve:home:100",
        "host_id": "pve:home:node:pve1",
        "native_id": "100",
        "name": "grafana",
        "kind": "vm",
        "state": "running",
        "template": False,
        "tags": [],
        "nics": [{"name": "net0", "ips": ["192.168.1.55/24"]}],
        **kw,
    }


def test_only_guests_that_can_become_nodes_are_offered():
    found = guests.candidates(
        [
            guest(),
            guest(id="b", tags=["opstend-vm"]),
            guest(id="c", template=True),
            guest(id="d", state="stopped", nics=[]),
            guest(id="e", kind="lxc"),
            guest(id="f", nics=[{"ips": ["192.168.1.9/24"]}]),
        ],
        nodes=[{"address": "192.168.1.9:8443"}],
        hosts=[],
    )
    by_id = {c["guest"]: c for c in found}
    assert set(by_id) == {"pve:home:100", "d", "e"}
    assert by_id["pve:home:100"]["ways"] == ["login", "guest-agent"]
    assert by_id["e"]["ways"] == ["login"], "a container has no guest agent"
    assert not by_id["d"]["fits"] and by_id["d"]["reason"]
    assert found[-1]["guest"] == "d", "those that fit come first"


def test_the_setup_command_takes_only_a_login_and_a_key():
    argv = guests.setup_command("opstend-setup", PUBLIC)
    assert argv[:2] == ["/bin/sh", "-c"] and PUBLIC in argv[2]
    for bad_user, bad_key in (("a b", PUBLIC), ("opstend-setup", "ssh-ed25519 x'; rm -rf /")):
        with pytest.raises(ValueError):
            guests.setup_command(bad_user, bad_key)


class Fleet:
    def __init__(self, labels=None, fail=False, voter=False):
        self.labels = {"voter": "no", "trust": "managed"} if labels is None else labels
        self.fail, self.voter, self.log = fail, voter, []

    async def join(self, request, progress):
        self.log.append(("join", request.user, request.labels, request.trust))
        if self.fail:
            raise RuntimeError("no join")
        return {"node_id": "n1", "host_id": "linux:n1", "name": request.name}

    def node(self, node_id):
        return {"labels": self.labels, "voter": self.voter}

    async def remove_node(self, node_id):
        self.log.append(("remove", node_id))

    async def drop_setup_login(self, address, host_key, private):
        self.log.append(("drop", address))


class FakeAgent:
    def __init__(self, code=0):
        self.code, self.seen = code, []

    async def run(self, argv, *, input_data="", timeout=60):
        self.seen.append(argv)
        return self.code


def progress():
    return Progress(Task(id="t", kind="linux", title="x"), lambda _t: None)


async def test_a_guest_joins_as_a_managed_node_without_a_vote():
    fleet = Fleet()
    request = guests.Adoption(guest(), "login", "ssh-ed25519 K", password="pw")
    done = await guests.adopt(request, fleet, progress())
    assert done["node_id"] == "n1"
    assert fleet.log[0] == ("join", "root", guests.LABELS, "managed")
    assert "voter=no" in guests.LABELS


async def test_a_node_with_a_vote_is_taken_out_again():
    fleet = Fleet(labels={"trust": "member"})
    with pytest.raises(guests.Refused, match="vote"):
        await guests.adopt(guests.Adoption(guest(), "login", "k", password="pw"), fleet, progress())
    assert ("remove", "n1") in fleet.log


async def test_a_login_is_needed_without_the_guest_agent():
    with pytest.raises(guests.Refused, match="password"):
        await guests.adopt(guests.Adoption(guest(), "login", "k"), Fleet(), progress())


async def test_the_guest_agent_way_puts_a_login_in_and_takes_it_out():
    fleet, agent = Fleet(), FakeAgent()

    async def first(address, key, private):
        fleet.log.append(("first", address))

    request = guests.Adoption(guest(), "guest-agent", "k")
    await guests.adopt(
        request, fleet, progress(), agent=agent,
        keypair=lambda: ("PRIVATE", PUBLIC), first_login=first,
    )  # fmt: skip
    assert agent.seen and [x[0] for x in fleet.log] == ["first", "join", "drop"]
    assert fleet.log[1][1] == "opstend-setup"


async def test_the_one_off_login_goes_also_when_the_join_fails():
    fleet = Fleet(fail=True)
    with pytest.raises(RuntimeError, match="no join"):
        await guests.adopt(
            guests.Adoption(guest(), "guest-agent", "k"), fleet, progress(),
            agent=FakeAgent(), keypair=lambda: ("P", PUBLIC),
        )  # fmt: skip
    assert ("drop", "192.168.1.55") in fleet.log


async def test_a_container_has_no_guest_agent_way():
    with pytest.raises(guests.Refused, match="guest agent"):
        await guests.adopt(
            guests.Adoption(guest(kind="lxc"), "guest-agent", "k"), Fleet(), progress(),
            agent=FakeAgent(), keypair=lambda: ("P", PUBLIC),
        )  # fmt: skip


async def test_a_node_that_holds_a_vote_is_refused_even_with_the_right_labels():
    fleet = Fleet(voter=True)
    with pytest.raises(guests.Refused, match="vote"):
        await guests.adopt(guests.Adoption(guest(), "login", "k", password="pw"), fleet, progress())
    assert ("remove", "n1") in fleet.log


async def test_the_guest_agent_runs_one_program_and_reports_how_it_ended():
    class Api:
        def __init__(self):
            self.asked = []
            self.polls = 0

        async def post(self, path, **data):
            self.asked.append((path, data))
            return {"pid": 7}

        async def get(self, path, **params):
            self.polls += 1
            return {"exited": 1 if self.polls > 1 else 0, "exitcode": 0}

    async def no_sleep(_s):
        return None

    api = Api()
    agent = guests.QemuAgent(api, "pve1", 100, sleep=no_sleep)
    assert await agent.run(["/bin/true"]) == 0
    assert api.asked == [("/nodes/pve1/qemu/100/agent/exec", {"command": ["/bin/true"]})]
