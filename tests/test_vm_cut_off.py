"""A first start that fails because the leader has no way into the machine's network says
so, where only the server it runs on has one (#1083)."""

import asyncio
from types import SimpleNamespace

import pytest

from opstend import directory_vm
from opstend.core.jobs import JobError
from opstend.workloads.backends import libvirt_vm, proxmox_vm, vm
from test_guest_vm import Fleet, backend, provision

CUT_OFF = "lead cannot reach the virtual machine of Adminer"


def failing(answer) -> Fleet:
    class CutOff(Fleet):
        async def cut_off(self, server, address, name):
            self.calls.append(("cut_off", server, address, name))
            return await answer()

    return CutOff("first_boot")


def undone(fleet: Fleet) -> bool:
    return fleet.calls[-1][2] == "remove"


def test_the_job_says_that_only_the_server_reaches_the_machine():
    async def said() -> str:
        return CUT_OFF

    fleet = failing(said)
    with pytest.raises(JobError) as failed:
        provision(backend(fleet=fleet))
    assert str(failed.value) == CUT_OFF and undone(fleet)
    assert ("cut_off", "n1", "192.0.2.77", "Adminer") in fleet.calls


async def nothing() -> str:
    return ""


async def breaks() -> str:
    raise RuntimeError("the check broke")


async def hangs() -> str:
    await asyncio.sleep(60)
    return CUT_OFF


@pytest.mark.parametrize("answer", [nothing, breaks, hangs])
def test_a_check_that_says_nothing_leaves_the_first_error(answer, monkeypatch):
    monkeypatch.setattr(vm, "REACH_CHECK_S", 0.05)
    fleet = failing(answer)
    with pytest.raises(JobError, match="no ssh"):
        provision(backend(fleet=fleet))
    assert undone(fleet)


def node(monkeypatch, *, here: bool, there: object) -> SimpleNamespace:
    """The leader `lead`, whose own try gets there or not; asked, the server says `there`."""
    asked: list[tuple[str, str]] = []

    async def answers(address, port):
        return here

    monkeypatch.setattr(proxmox_vm, "_answers", answers)

    async def on_server(rt, server, request, timeout, command):
        asked.append((server, command))
        if isinstance(there, Exception):
            raise there
        return {"192.0.2.77:22": there}

    monkeypatch.setattr(directory_vm, "on_server", on_server)
    names = {"n0": {"name": "lead"}, "n1": {"name": "pve"}}
    return SimpleNamespace(
        config=SimpleNamespace(node=SimpleNamespace(id="n0")),
        store=SimpleNamespace(get=lambda _kind, ident: names.get(ident)),
        asked=asked,
    )


def cut_off(rt, server: str = "n1", fleet=proxmox_vm.RuntimeFleet) -> str:
    return asyncio.run(fleet(rt).cut_off(server, "192.0.2.77", "Adminer"))


def test_the_server_is_asked_when_the_leader_gets_nowhere(monkeypatch):
    rt = node(monkeypatch, here=False, there="")
    said = cut_off(rt)
    assert said.startswith(CUT_OFF) and "only pve" in said
    assert rt.asked == [("n1", "reach-probe")]


@pytest.mark.parametrize(
    ("here", "there", "server"),
    [(True, "", "n1"), (False, "timeout", "n1"), (False, "", "n0")],
    ids=["leader-gets-there", "nobody-connects", "the-leader-itself"],
)
def test_nothing_is_claimed_that_was_not_seen(here, there, server, monkeypatch):
    assert cut_off(node(monkeypatch, here=here, there=there), server) == ""


def test_a_server_that_does_not_know_the_question_changes_nothing(monkeypatch):
    rt = node(monkeypatch, here=False, there=JobError("invalid request: targets"))
    with pytest.raises(JobError):
        cut_off(rt)  # the caller keeps its first error


def test_behind_libvirt_the_server_does_the_first_start_itself(monkeypatch):
    rt = node(monkeypatch, here=False, there="")
    assert cut_off(rt, fleet=libvirt_vm.ServerFleet) == "" and rt.asked == []


@pytest.mark.parametrize(
    ("error", "gets_there"),
    [(None, True), (ConnectionRefusedError(), True), (TimeoutError(), False),
     (OSError("no route to host"), False)],
)  # fmt: skip
async def test_a_refusal_gets_to_the_machine_and_silence_does_not(error, gets_there, monkeypatch):
    async def open_connection(address, port):
        if error is not None:
            raise error
        return None, SimpleNamespace(close=lambda: None)

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    assert await proxmox_vm._answers("192.0.2.77", 22) is gets_there
