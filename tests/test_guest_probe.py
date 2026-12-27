"""The server of a machine says whether the node in it answers at an address (#923): only
for its own machines, only at addresses seen on the machine's network card, yes or no."""

import asyncio
from types import SimpleNamespace

import pytest

from opstend.cluster import guest_probe

MAC = "52:54:00:aa:bb:cc"
OLD, NEW = "192.168.122.50", "192.168.122.60"


def server(monkeypatch, *, seen=(NEW,), here="server", kind="libvirt-vm", answers=True):
    guest = {"kind": kind, "node": "opr-mqtt", "server": here, "address": OLD, "mac": MAC}
    store = SimpleNamespace(
        list=lambda k: [{"id": "mqtt", "guest": guest}] if k == "workload" else []
    )
    rt = SimpleNamespace(
        store=store,
        config=SimpleNamespace(node=SimpleNamespace(id="server")),
        probing=set(),
    )
    asked, probed = [], []

    async def ask(rt_, node_id, **request):
        asked.append((node_id, request))
        return {"addresses": list(seen)}

    async def through(rt_, node_id, url):
        probed.append((node_id, url))
        await asyncio.sleep(0.01)
        return answers

    monkeypatch.setattr(guest_probe.guest_door, "_ask", ask)
    monkeypatch.setattr(guest_probe.guest_door, "_gets_through", through)
    return rt, asked, probed


async def test_an_address_seen_on_the_machines_card_is_tried_on_the_cluster_port(monkeypatch):
    rt, asked, probed = server(monkeypatch)
    assert await guest_probe.answers(rt, "opr-mqtt", NEW) is True
    assert asked == [("server", {"action": "where", "workload": "mqtt", "mac": MAC, "target": OLD})]
    assert probed == [("opr-mqtt", f"https://{NEW}:47471")]


async def test_the_address_it_had_may_always_be_tried(monkeypatch):
    rt, _, probed = server(monkeypatch, seen=())
    assert await guest_probe.answers(rt, "opr-mqtt", OLD) is True
    assert probed


@pytest.mark.parametrize(
    ("given", "node", "address"),
    [
        ({}, "opr-mqtt", "10.0.0.9"),  # not seen on its card
        ({}, "other", NEW),  # no machine of that node
        ({"here": "elsewhere"}, "opr-mqtt", NEW),
        ({"kind": "proxmox-vm"}, "opr-mqtt", NEW),
        ({"answers": False}, "opr-mqtt", NEW),
    ],
)
async def test_anything_else_is_a_plain_no(monkeypatch, given, node, address):
    rt, _, probed = server(monkeypatch, **given)
    assert await guest_probe.answers(rt, node, address) is False
    assert bool(probed) is ("answers" in given)


async def test_one_probe_for_a_machine_at_a_time(monkeypatch):
    rt, _, probed = server(monkeypatch)
    found = await asyncio.gather(
        guest_probe.answers(rt, "opr-mqtt", NEW), guest_probe.answers(rt, "opr-mqtt", NEW)
    )
    assert sorted(found) == [False, True] and len(probed) == 1
    assert await guest_probe.answers(rt, "opr-mqtt", NEW) is True
