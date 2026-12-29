"""Installing an application as a VM says what it waits for and why it gave up, a fixed
address reaches the machine or is refused, and a failed installation can simply be done
again (#1007)."""

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.core import inflight
from opstend.core.jobs import JobError
from opstend.core.store import Store
from opstend.proxmox import guest_vm as hostside
from opstend.workloads import declined, guests, manager
from opstend.workloads.backends import proxmox_vm as pv
from opstend.workloads.backends import vm
from opstend.workloads.models import Workload
from test_guest_vm import Api, Fleet, backend, provision
from test_vm_deploy import PermApi, world


def said_on_the_job(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    said: list[str] = []

    async def tell(sentence: str) -> None:
        said.append(str(sentence))

    monkeypatch.setattr(inflight, "tell", tell)
    return said


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_a_missing_address_is_explained_while_waiting_and_at_the_end(monkeypatch):
    said = said_on_the_job(monkeypatch)
    clock = Clock()
    b = pv.ProxmoxVmBackend(Api(agent_after=10**6), Fleet(), sleep=clock.sleep, clock=clock)
    with pytest.raises(JobError) as failed:
        asyncio.run(b.wait_address("pve1", 9700, "bc:24:11:aa:bb:cc"))
    assert clock.now > pv.ADDRESS_WAIT_S
    assert "DHCP" in str(failed.value) and "package sources" in str(failed.value)
    assert said[0].startswith("The virtual machine is starting")
    assert len(said) == 2 and "You can cancel and give a fixed address" in said[1]


def test_a_slow_first_start_is_explained(monkeypatch):
    said = said_on_the_job(monkeypatch)
    monkeypatch.setattr(vm, "NOTICE_S", 0.01)

    class Slow(Fleet):
        async def first_boot(self, address, host_key, private):
            await asyncio.sleep(0.05)

    provision(backend(fleet=Slow()))
    assert any("does not answer at 192.0.2.77 yet" in s for s in said)
    assert "The virtual machine joins your servers." in said


def test_a_fixed_address_is_checked_before_anything_is_made():
    class Checking(Fleet):
        async def on_server(self, server, request, timeout):
            out = await super().on_server(server, request, timeout)
            return {"gateway": "192.0.2.1"} if request["action"] == "check_address" else out

    fleet = Checking()
    guest = provision(backend(fleet=fleet), address="192.0.2.50/24")
    asked = [c[3] for c in fleet.calls if c[0] == "server"]
    assert [a["action"] for a in asked][:2] == ["check_address", "create"]
    assert asked[1]["address"] == "192.0.2.50/24" and asked[1]["gateway"] == "192.0.2.1"
    assert guest.address == "192.0.2.50"


@pytest.mark.parametrize(("static", "address"), [(True, "10.0.0.50/24"), (False, "")])
async def test_a_first_installation_gives_the_machine_the_address(monkeypatch, static, address):
    """A move keeps passing the address on as an additional one."""
    fleet = Fleet()
    rt, w = world(PermApi(), fleet, monkeypatch)
    w.address = "10.0.0.50/24"
    await guests.make(rt, w, "linux:pve", static=static)
    create = next(c[3] for c in fleet.calls if c[0] == "server" and c[2] == "create")
    assert create["address"] == address


def pve_server(answers_ping: str = "10.0.0.8"):
    def run(argv: list[str]) -> str:
        if argv[:5] == ["ip", "-j", "-4", "route", "show"]:
            return '[{"gateway": "10.0.0.1", "dev": "vmbr0"}]'
        if argv[:4] == ["ip", "-j", "-4", "addr"]:
            return (
                '[{"addr_info": [{"family": "inet", "scope": "global", '
                '"local": "10.0.0.5", "prefixlen": 24}]}]'
            )
        if argv[:3] == ["ip", "-j", "-d"]:
            return '[{"linkinfo": {"info_kind": "bridge"}}]'
        return "1 received" if argv[-1] == answers_ping else "0 received"

    return run


def check(address: str, **more: Any) -> dict[str, Any]:
    request = hostside.Request(action="check_address", bridge="vmbr0", address=address, **more)
    return hostside.handle(request, pve_server())


def test_the_server_names_its_gateway_and_refuses_an_address_in_use():
    assert check("10.0.0.20/24") == {"gateway": "10.0.0.1", "own": "10.0.0.5/24"}
    assert check("10.0.0.20/24", gateway="10.0.0.2")["gateway"] == "10.0.0.2"
    assert check("10.0.0.8/24")["refused"] == "in_use"
    assert check("10.9.0.20/24")["refused"] == "gateway"


@pytest.mark.parametrize(
    ("why", "said"),
    [("in_use", "already in use"), ("gateway", "not in the network"), ("no_gateway", "no gateway")],
)
def test_the_job_says_what_the_server_refused_in_a_sentence(why, said):
    class Refusing(Fleet):
        async def on_server(self, server, request, timeout):
            await super().on_server(server, request, timeout)
            return {"refused": why, "gateway": "192.0.2.1", "own": "192.0.2.5/24"}

    fleet = Refusing()
    with pytest.raises(JobError, match=said):
        provision(backend(fleet=fleet), address="192.0.2.50/24")
    assert [c[2] for c in fleet.calls] == ["check_address"]  # nothing was made


@pytest.mark.parametrize(
    ("address", "gateway", "said"),
    [
        ("10.0.0.20/24", "", ""),
        ("10.9.0.20/24", "10.9.0.1", ""),
        ("10.0.0.20/24", "10.9.0.1", "gateway"),
        ("10.0.0.5/24", "", "already in use"),
        ("10.0.0.20/24", "10.0.0.20", "already in use"),
        ("10.9.0.20/24", "", "not in the network of this server"),
    ],
)
def test_what_the_numbers_alone_show_is_said_before_a_job_is_made(address, gateway, said):
    w = Workload(id="a", name="A", runtime="proxmox-vm", address=address, gateway=gateway)
    refused = str(manager.address_refusal(w, ["10.0.0.5"]))
    assert said in refused if said else refused == ""


@pytest.mark.parametrize(
    ("runtime", "address", "gateway", "expected"),
    [
        ("proxmox-vm", "10.0.0.20/24", "10.0.0.1", ""),
        ("podman", "10.0.0.20/24", "", ""),
        ("libvirt-vm", "10.0.0.20/24", "", "not possible"),
        ("podman", "10.0.0.20/24", "10.0.0.1", "gateway"),
        ("proxmox-vm", None, "10.0.0.1", "gateway"),
    ],
)
def test_what_was_typed_is_never_dropped_in_silence(runtime, address, gateway, expected):
    w = Workload(id="a", name="A", runtime=runtime, address=address, gateway=gateway)
    refused = str(manager.address_refusal(w))
    assert expected in refused if expected else refused == ""


def failed_install(vms: list[dict[str, Any]] | None, **more: Any):
    class Cluster:
        async def get(self, path: str) -> Any:
            if vms is None:
                raise ConnectionError("no answer")
            return vms

    store = Store(":memory:")
    doc = {
        **Workload(id="adminer", name="Adminer", runtime="proxmox-vm").model_dump(mode="json"),
        "state": "failed",
        "never_held_data": True,
        "host_id": "linux:pve",
        **more,
    }
    rt: Any = SimpleNamespace(
        store=store,
        engine=SimpleNamespace(list=lambda **_: []),
        proxmox_adapter_for=lambda host_id: Cluster(),
    )
    return rt, doc


@pytest.mark.parametrize(
    "more",
    [
        {"state": "running"},
        {"never_held_data": False},
        {"has_data": True},
        {"guest": {"vmid": 9700}},
        {"runtime": "libvirt-vm"},
    ],
)
def test_only_an_installation_that_left_nothing_is_done_again(more):
    assert declined.failed_machine(*failed_install([]))
    assert declined.failed_machine(*failed_install([], state="draft"))  # as a job leaves it
    assert not declined.failed_machine(*failed_install([], **more))


@pytest.mark.parametrize(
    ("vms", "gone"),
    [([], True), ([{"name": "other"}], True), ([{"name": "vm-adminer"}], False), (None, False)],
)
def test_the_server_is_asked_and_no_answer_counts_as_a_machine_left(vms, gone):
    assert asyncio.run(declined.machine_gone(*failed_install(vms))) is gone
