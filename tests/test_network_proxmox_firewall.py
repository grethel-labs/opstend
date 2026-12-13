"""Each Proxmox system OpsTend uses is also a read-only network source: its firewall."""

from __future__ import annotations

import httpx
import pytest

from opstend.adapters.proxmox import Proxmox
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.network import modules
from opstend.network.sources import Problem, Read, SourceError
from opstend.network.sources.proxmox_firewall import SOURCE, ProxmoxFirewall
from opstend.proxmox import firewall
from opstend.runtime import Runtime
from test_proxmox_firewall import served, written


def pve(cluster: str = "home", **kw) -> Proxmox:
    return Proxmox("https://192.0.2.2:8006", "opstend@pve!opstend", "s", cluster=cluster,
                   transport=served(written(), **kw))  # fmt: skip


async def test_snapshot_has_rules_and_gaps():
    source = ProxmoxFirewall(pve())
    assert (source.id, source.type, source.site) == ("proxmox-firewall:home", SOURCE, "default")
    assert source.reads == frozenset({Read.FIREWALL}) and source.actions == frozenset()
    snap = await source.snapshot()
    view = await firewall.read(pve())
    assert snap.firewall == firewall.rules(view, source.id)[0]
    assert snap.gaps == [] and not snap.devices and not snap.networks
    # A part that could not be read: the firewall is incomplete, the rest is there.
    partial = await ProxmoxFirewall(pve(status={"/cluster/firewall/ipset": 403})).snapshot()
    assert partial.gaps == [Read.FIREWALL.value] and len(partial.firewall) == 6


async def test_unreachable_raises_source_error():
    def down(request: httpx.Request) -> None:
        if request.url.path.endswith("/cluster/firewall/options"):
            raise httpx.ConnectError("no route to host 192.0.2.2")

    with pytest.raises(SourceError) as caught:
        await ProxmoxFirewall(pve(fail=down)).snapshot()
    assert caught.value.problem == Problem.UNREACHABLE
    assert "192.0.2.2" not in str(caught.value), "never the device's own error text"
    for code, problem in ((401, Problem.SIGN_IN), (403, Problem.PERMISSION)):
        with pytest.raises(SourceError) as caught:
            await ProxmoxFirewall(pve(status={"/cluster/firewall/options": code})).snapshot()
        assert caught.value.problem == problem


async def leader(tmp_path) -> Runtime:
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    assert rt.raft.role == Role.LEADER
    return rt


async def test_sources_include_one_per_proxmox_integration(tmp_path):
    rt = await leader(tmp_path)
    rt.integrations.proxmox += [pve("home"), pve("lab")]
    found = [s for s in modules.sources(rt) if s.type == SOURCE]
    assert [s.id for s in found] == ["proxmox-firewall:home", "proxmox-firewall:lab"]
    assert all(isinstance(s, ProxmoxFirewall) for s in found)
    await rt.stop()


async def test_overview_names_type(tmp_path):
    rt = await leader(tmp_path)
    rt.integrations.proxmox.append(pve("home"))
    snapshot: dict = {}
    await modules.collect(rt, snapshot)
    assert len(snapshot["firewall"]) == 6
    (entry,) = [e for e in modules.overview(rt) if e["type"] == SOURCE]
    assert entry["id"] == "proxmox-firewall:home" and entry["origin"] == "proxmox"
    assert entry["ok"] is True and entry["counts"]["firewall"] == 6
    assert entry["about"]["official"] is True and entry["about"]["actions"] == []
    assert entry["about"]["label"] == "Proxmox firewall"
    assert entry["about"]["reads"] == ["firewall"]
    # No lab claim before a live check happened.
    assert entry["about"]["tested"].startswith("Built from the Proxmox VE 9.2.2 API")
    await rt.stop()
