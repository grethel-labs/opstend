"""The server that carries OpsTend's own guest joins it, and may run its services (#992)."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend import carrier, secretstore
from opstend.api.app import build_app
from opstend.api.carrier_api import PATH
from opstend.core.models import Guest, GuestKind
from opstend.proxmox import core_guest as cg
from opstend.workloads.models import Workload
from test_openbao import bao, live, rt  # noqa: F401 - fixtures


def _all_managed(runtime) -> None:
    for n in runtime.store.list("node"):
        runtime.store.put(
            "node", n["id"], {**n, "labels": {**n.get("labels", {}), "trust": "managed"}}
        )


def test_only_the_recorded_server_may_run_openbao_as_a_managed_node(rt, bao):  # noqa: F811
    live(rt)
    found = rt.adapters()["openbao"]
    w = Workload(id="openbao", name="OpenBao", adapter="openbao",
                 services=[], resources={"cpus": 0.5, "memory_mb": 128})  # fmt: skip
    wanted, _ = secretstore.choose_host(rt, w, found)
    _all_managed(rt)
    assert secretstore.choose_host(rt, w, found)[0] is None  # any managed machine: no
    node = next(n for n in rt.store.list("node") if n.get("host_id") == wanted)
    rt.store.set_meta(carrier.META, json.dumps({"node": node["id"], "address": "192.0.2.77"}))
    assert secretstore.choose_host(rt, w, found)[0] is None  # its name alone: no
    rt.store.set_meta(carrier.META, json.dumps({"node": node["id"], "address": node["address"]}))
    assert secretstore.choose_host(rt, w, found)[0] is None  # never heard from there
    rt.seen_from[node["id"]] = "192.0.2.99"  # the code used on another machine
    assert secretstore.choose_host(rt, w, found)[0] is None
    rt.seen_from[node["id"]] = node["address"]
    assert secretstore.choose_host(rt, w, found)[0] == wanted


def test_when_the_guest_moves_nothing_new_goes_to_the_old_server(rt, bao):  # noqa: F811
    live(rt)
    node = next(n for n in rt.fleet().nodes() if n.host_id)
    rt.store.set_meta(
        carrier.META, json.dumps({"node": node.id, "vmid": "100", "guest": "opstend-core"})
    )
    here = Guest(id="g", host_id=node.host_id, kind=GuestKind.LXC, native_id="100",
                 name="opstend-core")  # fmt: skip
    assert carrier.moved_to(rt.store, node, []) is None  # Proxmox does not say
    assert carrier.moved_to(rt.store, node, [here]) is None
    away = here.model_copy(update={"host_id": "proxmox:other"})
    assert carrier.moved_to(rt.store, node, [away]) == "proxmox:other"
    other = away.model_copy(update={"name": "something-else"})
    assert carrier.moved_to(rt.store, node, [other]) is None


def test_the_join_code_is_only_given_at_the_servers_own_door(rt):  # noqa: F811
    body = {"node": "node-pve", "address": "192.0.2.5"}
    good = {carrier.HEADER: carrier.key(rt.data_dir)}
    with TestClient(build_app(rt), client=("127.0.0.1", 5000)) as here:
        outside = TestClient(here.app, client=("192.0.2.9", 5000))
        assert outside.post(PATH, json=body, headers=good).status_code == 403
        assert here.post(PATH, json=body).status_code == 403
        assert here.post(PATH, json=body, headers={carrier.HEADER: "x"}).status_code == 403
        assert here.get(PATH).status_code == 403
        assert not rt.store.meta(carrier.META)
        assert here.get(PATH, headers=good).json() == {"node": "", "joined": False}


def _server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, joins: bool):
    (tmp_path / "etc/opstend").mkdir(parents=True)
    (tmp_path / "etc/opstend/opstend.yaml").write_text(
        "node:\n  id: node-pve\n  address: 192.0.2.5\n"
    )
    did: list[str] = []
    asked: list[list[str]] = []

    def gexec(ctx, st, argv, **kw):
        asked.append(argv)
        if "--joined" in argv:
            return "yes\n" if joins else "no\n"
        return "opstend1.code\n"

    monkeypatch.setattr(cg, "gexec", gexec)
    clock = iter(range(0, 100000, 30))
    ctx = cg.Ctx(
        layout=cg.Layout(root=tmp_path), state=tmp_path / "state",
        run=lambda argv, **_: did.append(" ".join(argv)) or "",
        now=lambda: float(next(clock)), sleep=lambda s: None,
    )  # fmt: skip
    ctx.state.mkdir()
    cg.save(
        ctx,
        {
            "id": "a1b2c3d4e5f6",
            "mode": "new",
            "state": "running",
            "vmid": 100,
            "name": "opstend-core",
            "address": "192.0.2.6",
        },
    )
    return ctx, did, asked


def test_the_server_joins_with_a_code_from_the_guest(tmp_path: Path, monkeypatch):
    ctx, did, asked = _server(tmp_path, monkeypatch, joins=True)
    assert cg.handle(cg.Request(action="join-server"), ctx) == {"joined": True, "already": False}
    token = tmp_path / "etc/opstend/secrets/join-token"
    assert token.read_text() == "opstend1.code\n" and token.stat().st_mode & 0o077 == 0
    assert asked[0][-8:-4] == ["--node", "node-pve", "--address", "192.0.2.5"]
    assert asked[0][-4:] == ["--vmid", "100", "--guest", "opstend-core"]
    assert "systemctl restart opstend.service" in did
    # once it is a member, running again changes nothing
    (tmp_path / "var/lib/opstend/cluster").mkdir(parents=True)
    (tmp_path / "var/lib/opstend/cluster/node.crt").write_text("x")
    did.clear()
    assert cg.handle(cg.Request(action="join-server"), ctx)["already"] and not did


def test_a_server_that_does_not_get_there_is_left_as_before(tmp_path: Path, monkeypatch):
    ctx, did, _ = _server(tmp_path, monkeypatch, joins=False)
    with pytest.raises(cg.Refused):
        cg.handle(cg.Request(action="join-server"), ctx)
    assert did[-1] == "systemctl disable --now opstend.service"
    assert not (tmp_path / "etc/opstend/secrets/join-token").exists()


@pytest.mark.parametrize(("there", "updated"), [("1.168.9", True), ("2.0.0", False)])
def test_repair_ends_the_forward_and_never_goes_back_a_release(
    tmp_path: Path, monkeypatch, there: str, updated: bool
):
    ctx, _, _ = _server(tmp_path, monkeypatch, joins=True)
    done: list[str] = []
    monkeypatch.setattr(cg, "gexec", lambda *a, **k: f"opstend {there}\n")
    monkeypatch.setattr(cg, "drop_forward", lambda ctx: done.append("forward"))
    monkeypatch.setattr(cg, "own_wheel", lambda ctx: tmp_path / "opstend-1.200.0-py3-none-any.whl")
    monkeypatch.setattr(cg, "_install_in_guest", lambda *a: done.append("install"))
    assert cg.handle(cg.Request(action="repair"), ctx)["updated"] is updated
    assert done == (["forward", "install"] if updated else ["forward"])
