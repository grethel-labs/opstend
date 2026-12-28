"""One application never gets a second virtual machine of its name: not beside one that is
left over from a job another leader took over, nor beside one still being made (#966). A
finished machine that was kept stopped, or runs on another server, is no obstacle."""

import asyncio
import fcntl
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import actions, directory_vm, i18n
from opstend.core import jobs
from opstend.core.jobs import JobError, Step
from opstend.core.store import Store
from opstend.proxmox import guest_vm as hostside
from opstend.workloads import declined
from opstend.workloads.backends import proxmox_vm, vm
from opstend.workloads.models import Workload
from test_guest_vm import (  # noqa: F401  (`image` is a fixture)
    MEMINFO,
    Fleet,
    Pve,
    backend,
    image,
    provision,
    req,
)

NAME = "vm-adminer"


class Cluster(Pve):
    """A server that already has virtual machines."""

    def __init__(self, folder: Path, **vms: dict[str, Any]) -> None:
        super().__init__(folder)
        self.vms = {
            int(k[1:]): {"name": NAME, "node": "pve1", "status": "stopped", "tags": "opstend-vm",
                         "unfinished": False, **v}
            for k, v in vms.items()
        }  # fmt: skip

    def __call__(self, argv: list[str]) -> str:
        if argv[:3] == ["pvesh", "get", "/cluster/resources"]:
            found = [{"vmid": v, **doc} for v, doc in self.vms.items()]
            new = [{"vmid": v, "tags": "opstend-vm"} for v in self.ours if v not in self.vms]
            return json.dumps(found + new)
        for vmid, doc in self.vms.items():
            if argv[:2] == ["pvesh", "get"] and argv[2].endswith(f"/qemu/{vmid}/config"):
                return json.dumps({"cicustom": "user=x"} if doc["unfinished"] else {})
        if argv[:2] == ["qm", "destroy"] and int(argv[2]) in self.vms:
            self.calls.append(argv)
            del self.vms[int(argv[2])]
            return ""
        return super().__call__(argv)


def create(pve: Pve) -> dict[str, Any]:
    return hostside.handle(req(), pve, lambda: MEMINFO)


def made(pve: Pve) -> bool:
    return any(c[:2] == ["qm", "create"] for c in pve.calls)


@pytest.mark.parametrize(
    "held",
    [
        {"unfinished": True},
        {"unfinished": True, "node": "pve2", "status": "running"},
        {"status": "running"},
    ],
)
def test_no_second_machine_beside_a_left_over_or_running_one(tmp_path, image, held):  # noqa: F811
    pve = Cluster(tmp_path, v105=held)
    unfinished = held.get("unfinished", False)
    assert create(pve) == {"refused": "exists", "vmid": 105, "unfinished": unfinished}
    assert not made(pve) and 105 in pve.vms


@pytest.mark.parametrize(
    "held",
    [
        {},  # kept stopped, with its data, by a removal or a move
        {"node": "pve2", "status": "running"},  # the machine that is being moved here
        {"name": "vm-other", "unfinished": True},
        {"tags": "", "status": "running"},  # somebody's own machine
    ],
)
def test_other_machines_are_no_obstacle(tmp_path, image, held):  # noqa: F811
    pve = Cluster(tmp_path, v105=held)
    assert create(pve)["vmid"] == 9700 and made(pve)


def test_a_second_creation_waits_for_the_first(tmp_path, image, monkeypatch):  # noqa: F811
    pve = Cluster(tmp_path)
    started, go, queued = threading.Event(), threading.Event(), threading.Event()
    answers: dict[str, dict[str, Any]] = {}

    def flock(fd: int, operation: int) -> None:
        if threading.current_thread().name == "second":
            queued.set()
        fcntl.flock(fd, operation)

    monkeypatch.setattr(hostside, "fcntl", SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX))

    def slow(argv: list[str]) -> str:
        if argv[:2] == ["qm", "create"]:
            started.set()
            assert go.wait(5)
            out = pve(argv)
            pve.vms[9700] = {"name": NAME, "node": "pve1", "status": "running",
                             "tags": "opstend-vm", "unfinished": True}  # fmt: skip
            return out
        return pve(argv)

    def ask(run: Any) -> None:
        answers[threading.current_thread().name] = create(run)

    first = threading.Thread(target=ask, args=(slow,), name="first")
    second = threading.Thread(target=ask, args=(pve,), name="second")
    first.start()
    assert started.wait(5)
    second.start()
    assert queued.wait(5)  # it asks for the lock the first one holds
    second.join(0.2)
    assert second.is_alive()  # held back while the first is at work
    go.set()
    first.join(5)
    second.join(5)
    assert answers["first"]["vmid"] == 9700 and "refused" not in answers["first"]
    assert answers["second"] == {"refused": "exists", "vmid": 9700, "unfinished": True}
    assert [c[:2] for c in pve.calls].count(["qm", "create"]) == 1


def remove_unfinished(pve: Pve, vmid: int) -> dict[str, Any]:
    request = hostside.Request(action="remove_unfinished", vmid=vmid, name=NAME)
    return hostside.handle(request, pve)


def test_only_an_unfinished_machine_of_that_name_here_is_removed(tmp_path, image):  # noqa: F811
    pve = Cluster(tmp_path, v105={"unfinished": True, "status": "running"})
    assert remove_unfinished(pve, 105) == {"vmid": 105, "removed": True} and not pve.vms
    assert remove_unfinished(pve, 105) == {"vmid": 105, "removed": True}  # gone already
    for held in ({}, {"unfinished": True, "name": "vm-other"}, {"unfinished": True, "tags": ""},
                 {"unfinished": True, "node": "pve2"}):  # fmt: skip
        pve = Cluster(tmp_path, v105=held)
        with pytest.raises(RuntimeError, match="not removed"):
            remove_unfinished(pve, 105)
        assert 105 in pve.vms


# --- the job and the offer ------------------------------------------------------------


class Refusing(Fleet):
    async def on_server(self, server, request, timeout):
        out = await super().on_server(server, request, timeout)
        return {"refused": "exists", "vmid": 105} if request["action"] == "create" else out


def test_the_job_says_that_the_machine_exists_and_leaves_it_alone():
    fleet = Refusing()
    with pytest.raises(JobError, match=r"already exists .*105") as failed:
        provision(backend(fleet=fleet))
    assert [c[2] for c in fleet.calls] == ["create"]  # no removal of what is there
    assert not getattr(failed.value, "left_behind", False)


def test_the_left_over_machine_goes_before_the_address_is_looked_at():
    fleet = Fleet()
    provision(backend(fleet=fleet), replaces=105, address="192.0.2.50/24")
    asked = [c[3] for c in fleet.calls if c[0] == "server"]
    assert [a["action"] for a in asked][:3] == ["remove_unfinished", "check_address", "create"]
    assert asked[0]["vmid"] == 105 and asked[0]["name"] == NAME


def test_the_log_names_the_deleted_and_the_new_machine_each_by_itself():
    noted: list[tuple[Any, ...]] = []
    b = backend()
    b.rt = SimpleNamespace(
        audit=SimpleNamespace(
            record=lambda actor, action, target, detail: noted.append((action, detail["vmid"]))
        )
    )
    provision(b, replaces=105)
    assert noted == [("workload.vm_delete", 105), ("workload.vm_create", 9700)]


ROW = {"vmid": 105, "name": NAME, "node": "pve1", "tags": "opstend-vm"}


def offered(
    rows: list[dict[str, Any]], config: dict[str, Any], finished: tuple[int, ...] = ()
) -> int:
    class Api:
        async def get(self, path: str) -> Any:
            if not path.endswith("/config"):
                return rows
            return {} if int(path.split("/")[-2]) in finished else config

    store = Store(":memory:")
    store.apply({"op": "put", "kind": "host", "id": "h", "data": {"id": "h", "name": "pve1"}})
    rt: Any = SimpleNamespace(store=store, proxmox_adapter_for=lambda host_id: Api())
    doc = Workload(id="adminer", name="Adminer", runtime="proxmox-vm").model_dump(mode="json")
    return asyncio.run(declined.unfinished_machine(rt, doc, "h"))


def test_only_the_one_unfinished_machine_of_opstend_here_is_offered():
    half = {"cicustom": "user=x"}
    assert offered([ROW], half) == 105
    assert offered([ROW], {}) == 0  # through its first start: it may hold data
    assert offered([{**ROW, "tags": ""}], half) == 0
    assert offered([{**ROW, "node": "pve2"}], half) == 0
    assert offered([ROW, {**ROW, "vmid": 106}], half) == 0  # two of them: none is picked
    others = [{**ROW, "vmid": 106, "tags": ""}, {**ROW, "vmid": 107, "name": "vm-other"}]
    assert offered([ROW, *others], half) == 105  # they stay and are no obstacle
    assert offered([ROW, {**ROW, "vmid": 108}], half, finished=(108,)) == 105


def test_a_job_that_deletes_a_machine_waits_for_a_person():
    step = Step(action="workload.deploy", params={"workload": "a", "replaces_vm": 105})
    assert jobs._waits_for_a_person(step)
    assert not jobs._waits_for_a_person(Step(action="workload.deploy", params={"workload": "a"}))


def test_a_stopped_machine_of_the_name_is_named_to_who_approves():
    rows = [
        {**ROW, "status": "stopped"},
        {**ROW, "vmid": 106, "status": "running"},
        {**ROW, "vmid": 107, "status": "stopped", "tags": ""},
        {**ROW, "vmid": 108, "status": "stopped", "name": "vm-other"},
    ]

    class Api:
        async def get(self, path: str) -> Any:
            return rows

    rt: Any = SimpleNamespace(proxmox_adapter_for=lambda host_id: Api())
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm")
    assert asyncio.run(declined.stopped_machines(rt, w, "h")) == [105]


@pytest.mark.parametrize(
    ("unfinished", "advice"),
    [(True, "Remove it there"), (False, "may hold data: find out what it belongs to")],
)
def test_only_an_unfinished_machine_is_advised_to_be_removed(unfinished, advice):
    assert advice in str(vm.exists_text(NAME, {"vmid": 105, "unfinished": unfinished}))


def test_a_finished_machine_is_named_before_an_unfinished_one(tmp_path, image):  # noqa: F811
    pve = Cluster(tmp_path, v105={"unfinished": True}, v106={"status": "running"})
    assert create(pve)["vmid"] == 106


def test_the_machine_notes_which_job_made_it(tmp_path, image):  # noqa: F811
    pve = Cluster(tmp_path)
    request = req().model_copy(update={"job": "j-1"})
    hostside.handle(request, pve, lambda: MEMINFO)
    said = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    assert said[said.index("--description") + 1].splitlines()[-1] == "Job: j-1"


def test_the_job_does_not_get_into_what_the_machine_says_about_its_data(tmp_path, image):  # noqa: F811
    """A kept machine is found by application and fleet; the job's line stands apart."""
    pve = Cluster(tmp_path)
    request = req().model_copy(update={"job": "j-1", "app": "adminer", "fleet": "ab:cd"})
    hostside.handle(request, pve, lambda: MEMINFO)
    said = next(c for c in pve.calls if c[:2] == ["qm", "create"])
    first, second = said[said.index("--description") + 1].split("\n")
    assert first.endswith("; application adminer; fleet ab:cd") and second == "Job: j-1"


def test_a_kept_machine_is_neither_offered_nor_removed_as_unfinished(tmp_path, image):  # noqa: F811
    """Kept data (#955): the machine went through its first start and stays stopped."""
    assert offered([{**ROW, "status": "stopped"}], {}) == 0
    pve = Cluster(tmp_path, v105={})
    with pytest.raises(RuntimeError, match="not removed"):
        remove_unfinished(pve, 105)
    assert 105 in pve.vms


async def test_a_server_that_does_not_know_the_job_yet_is_asked_without_it(monkeypatch):
    asked = []

    async def on_server(rt, server, request, timeout, command):
        asked.append(request)
        if "job" in request:
            raise JobError("The Proxmox VE server n refused: invalid request: job")
        return {"vmid": 1}

    monkeypatch.setattr(directory_vm, "on_server", on_server)
    fleet = proxmox_vm.RuntimeFleet(None)
    assert await fleet.on_server("n", {"action": "create", "job": "j"}, 1) == {"vmid": 1}
    assert asked == [{"action": "create", "job": "j"}, {"action": "create"}]
    with pytest.raises(JobError):
        monkeypatch.setattr(directory_vm, "on_server", _refuses)
        await fleet.on_server("n", {"action": "create", "job": "j"}, 1)


async def _refuses(*_a):
    raise JobError("The Proxmox VE server n refused: out of memory")


@pytest.mark.parametrize("lang", ["de", "es", "fr", "it"])
def test_who_approves_the_deletion_reads_it_whole_in_their_language(lang):
    store = Store(":memory:")
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm")
    store.put("workload", "adminer", w.model_dump(mode="json"))
    store.put("host", "h", {"id": "h", "name": "pve1"})
    said = actions.descriptions(store)["workload.deploy"][1](
        {"workload": "adminer", "host": "h", "replaces_vm": 105}
    )
    out = i18n.render(said.meta(), lang)
    assert "105" in out and NAME in out
    assert "virtual machine" not in out and "Deploy" not in out
