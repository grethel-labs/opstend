"""A machine OpsTend made whose application no longer points at it (#955): it is named, and
taken up again only where it is clearly this application's and a person says so."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from opstend import libvirt_vm
from opstend.core.models import Host, Node, NodeState, Platform
from opstend.core.store import Store
from opstend.proxmox import guest_vm
from opstend.workloads import kept, lost
from opstend.workloads.models import Workload

MAC = "52:54:00:aa:bb:01"


def app(**kw):
    return Workload(id="wiki", name="Wiki", runtime="libvirt-vm", host_id="linux:a", **kw)


def fleet(found, *, macs=(MAC,), secrets=()):
    store = Store(":memory:")
    store.put("host", "linux:a", Host(id="linux:a", name="server", platform=Platform.LINUX,
                                   address="10.0.0.1"))  # fmt: skip
    store.put("host", "linux:vm", Host(id="linux:vm", name="vm-wiki", platform=Platform.LINUX,
                                       macs=list(macs), address="10.0.0.7"))  # fmt: skip
    for ident, host, name in (("n-a", "linux:a", "server"), ("n-vm", "linux:vm", "vm-wiki")):
        store.put("node", ident, Node(id=ident, name=name, address="10.0.0.7", host_id=host,
                                      state=NodeState.HEALTHY))  # fmt: skip
    for secret_id in secrets:
        store.put("secret", secret_id, {"id": secret_id, "owner": "workload/wiki"})

    async def ask(server, request):
        return found

    return SimpleNamespace(store=store), ask


FOUND = {"exists": True, "ours": True, "name": "vm-wiki", "mac": MAC, "app": "wiki", "fleet": "f1"}


async def test_a_machine_that_is_clearly_this_applications_can_be_taken():
    rt, ask = fleet(FOUND)
    got = await lost.find(rt, app(), [], ask, "f1")
    assert got is not None and got.guest is not None and got.why_not == ""
    assert got.guest["host"] == "linux:vm" and got.guest["server"] == "n-a"
    assert got.guest["mac"] == MAC and got.secrets == {}


async def test_an_older_machine_without_the_fleet_mark_is_known_by_its_card():
    rt, ask = fleet(FOUND | {"app": "", "fleet": ""})
    assert (await lost.find(rt, app(), [], ask, "f1")).guest


@pytest.mark.parametrize(
    "found",
    [FOUND | {"ours": False}, FOUND | {"fleet": "another"}, FOUND | {"app": "other"}],
)
async def test_a_machine_of_someone_else_is_never_offered(found):
    rt, ask = fleet(found)
    got = await lost.find(rt, app(), [], ask, "f1")
    assert got is not None and got.guest is None and got.why_not


async def test_a_card_the_fleet_does_not_know_is_only_named():
    rt, ask = fleet(FOUND, macs=("52:54:00:00:00:09",))
    got = await lost.find(rt, app(), [], ask, "f1")
    assert got.guest is None and "vm-wiki" in got.text


async def test_no_machine_is_nothing_to_say():
    rt, ask = fleet({"exists": False})
    assert await lost.find(rt, app(), [], ask, "f1") is None


async def test_exactly_one_old_set_of_passwords_is_taken():
    rt, ask = fleet(FOUND, secrets=["wiki-db_password-0a1b2c3d"])
    got = await lost.find(rt, app(), ["db_password"], ask, "f1")
    assert got.secrets == {"db_password": "wiki-db_password-0a1b2c3d"} and got.guest


@pytest.mark.parametrize(
    "secrets", [[], ["wiki-db_password-0a1b2c3d", "wiki-db_password-11112222"]]
)
async def test_passwords_that_cannot_be_told_apart_are_not_guessed(secrets):
    rt, ask = fleet(FOUND, secrets=secrets)
    got = await lost.find(rt, app(), ["db_password"], ask, "f1")
    assert got.guest is None and "password" in got.why_not
    assert sorted(x["id"] for x in rt.store.list("secret")) == sorted(secrets)  # none goes


def test_a_new_machine_says_which_application_of_which_fleet_it_is():
    req = libvirt_vm.Request.model_construct(
        action="create",
        name="vm-wiki",
        app="wiki",
        fleet="f1",
        memory_mb=2048,
        cores=2,
        network="default",
    )
    text = libvirt_vm.domain_xml(req, MAC, *(3 * [libvirt_vm.POOL]))
    assert libvirt_vm.marks(f"{libvirt_vm.MARK}; application wiki; fleet f1") == ("wiki", "f1")
    assert "application wiki; fleet f1" in text
    assert libvirt_vm.marks(libvirt_vm.MARK) == ("", "")
    assert guest_vm.Request(action="create", app="wiki", fleet="f1").app == "wiki"


async def test_refusing_the_take_up_deletes_none_of_the_old_passwords():
    store = Store(":memory:")

    async def write(op):
        if op["op"] == "put":
            store.put(op["kind"], op["id"], op["data"])
        else:
            store.delete(op["kind"], op["id"])

    for secret_id in ("wiki-db_password-old", "wiki-token-new"):
        await write({"op": "put", "kind": "secret", "id": secret_id,
                     "data": {"id": secret_id, "owner": "workload/wiki"}})  # fmt: skip
    draft = {"id": "wiki", "state": "draft", "secrets": {"A": "wiki-db_password-old",
                                                         "B": "wiki-token-new"}}  # fmt: skip
    await write({"op": "put", "kind": "workload", "id": "wiki", "data": draft})
    await kept.hold(write, "wiki", ["wiki-db_password-old"])
    assert kept.find(store, "other") is None
    await kept.drop_draft(write, store, "wiki")
    assert [x["id"] for x in store.list("secret")] == ["wiki-db_password-old"]
    assert store.get("workload", "wiki") is None and kept.find(store, "wiki") is None


async def test_a_preview_waits_shortly_and_asks_a_silent_server_only_once(monkeypatch):
    asked = []

    async def hangs(server, request):
        asked.append(server)
        await asyncio.sleep(60)
        return {"exists": True}

    monkeypatch.setattr(lost, "PREVIEW_WAIT_S", 0.01)
    quick = lost.shortly(hangs, {})
    for _ in range(3):
        assert await quick("n-a", {"name": "vm-wiki"}) == {"exists": False}
    assert asked == ["n-a"]


async def test_what_a_preview_remembered_is_forgotten_after_its_moment(monkeypatch):
    async def none(server, request):
        return {"exists": False}

    now = [1000.0]
    monkeypatch.setattr(lost.time, "monotonic", lambda: now[0])
    seen: lost.Seen = {}
    quick = lost.shortly(none, seen)
    await quick("n-a", {"name": "vm-old"})
    now[0] += lost.REMEMBER_S + 1
    await quick("n-a", {"name": "vm-new"})
    assert list(seen) == [("n-a", "vm-new")]
