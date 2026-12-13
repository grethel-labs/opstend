"""The Proxmox firewall read into OpsTend's rules: every level (datacenter, node, guest),
security groups expanded in place, a part that cannot be read named as a gap, and
nothing shown as protecting while the datacenter firewall is off."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from opstend.adapters.proxmox import Proxmox
from opstend.core.models import RuleAction
from opstend.proxmox import firewall
from opstend.proxmox.firewall import FirewallView, Scope

DATA = Path(__file__).parent / "data" / "network"
SOURCE_ID = "proxmox-firewall:home"


def written() -> dict[str, Any]:
    found = json.loads((DATA / "proxmox-firewall.json").read_text())
    assert found.pop("_note").startswith("WRITTEN BY HAND")
    return dict(found)


def served(
    data: dict[str, Any],
    status: dict[str, int] | None = None,
    fail: Callable[[httpx.Request], None] | None = None,
) -> httpx.MockTransport:
    """Answers keyed by API path (with `?query` where the call has one); `status` answers
    a path with that error instead."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if fail is not None:
            fail(request)
        path = request.url.path.removeprefix("/api2/json")
        if request.url.query:
            path += "?" + request.url.query.decode()
        if status and path in status:
            return httpx.Response(status[path], json={"data": None})
        if path not in data:
            return httpx.Response(500, json={"errors": {"path": "unknown"}})
        return httpx.Response(200, json={"data": data[path]})

    return httpx.MockTransport(handler)


def pve(transport: httpx.MockTransport) -> Proxmox:
    return Proxmox("https://192.0.2.2:8006", "opstend@pve!opstend", "s", cluster="home",
                   transport=transport)  # fmt: skip


async def view_of(data: dict[str, Any], **kw: Any) -> FirewallView:
    return await firewall.read(pve(served(data, **kw)))


def on(data: dict[str, Any]) -> dict[str, Any]:
    """The same answers with the datacenter firewall turned on."""
    return {**data, "/cluster/firewall/options": {"enable": 1}}


async def test_read_every_level():
    view = await view_of(written())
    assert view.cluster == "home" and view.gaps == []
    assert [(s.kind, s.name) for s in view.scopes] == [
        ("cluster", ""), ("node", "pve1"), ("guest", "pve:home:101"),
    ]  # fmt: skip
    assert list(view.groups) == ["web"] and len(view.groups["web"]) == 2
    assert view.aliases == {"admin-pc": "192.0.2.10"}
    assert view.ipsets == {"management": ["192.0.2.0/24"]}


async def test_rules_of_disabled_cluster_are_disabled():
    view = await view_of(written())
    found, gaps = firewall.rules(view, SOURCE_ID)
    assert found and gaps == []
    assert all(r.enabled is False for r in found)
    # With the datacenter firewall on, the same rules apply.
    found, _ = firewall.rules(await view_of(on(written())), SOURCE_ID)
    assert all(r.enabled for r in found)


async def test_group_rules_expand_in_place():
    found, _ = firewall.rules(await view_of(on(written())), SOURCE_ID)
    guest = [r for r in found if r.id.startswith(f"{SOURCE_ID}:guest:")]
    assert [r.ports for r in guest] == ["80", "443", "22", None]
    orders = [r.order for r in guest]
    assert orders == sorted(orders) and len(set(orders)) == 4
    assert [r.id for r in guest[:2]] == [
        f"{SOURCE_ID}:guest:pve:home:101:0:0", f"{SOURCE_ID}:guest:pve:home:101:0:1",
    ]  # fmt: skip
    # Each node's rules, then the datacenter's for that node (pve-firewall: "add host
    # rules first, so that cluster wide rules can be overwritten"), then the guests'.
    assert [r.id.split(":")[2] for r in found] == ["node", "cluster", *["guest"] * 4]
    assert [r.order for r in found] == sorted(r.order for r in found)


def test_unknown_group_is_a_gap():
    view = FirewallView(
        cluster="home",
        scopes=[
            Scope("cluster", "", True, "DROP", "ACCEPT", []),
            Scope(
                "guest",
                "pve:home:101",
                True,
                "DROP",
                "ACCEPT",
                [{"pos": 0, "type": "group", "action": "missing", "enable": 1}],
            ),
        ],
        groups={},
        aliases={},
        ipsets={},
        gaps=[],
    )
    assert firewall.rules(view, SOURCE_ID) == ([], ["group missing"])


async def test_reject_becomes_drop():
    found, _ = firewall.rules(await view_of(written()), SOURCE_ID)
    reject = next(r for r in found if r.ports == "22")
    assert reject.action == RuleAction.DROP and reject.name == "no SSH from outside"


async def test_direction():
    found, _ = firewall.rules(await view_of(written()), SOURCE_ID)
    https = next(r for r in found if r.ports == "443")
    assert https.dst == "pve:home:101" and https.src == "any" and https.protocol == "tcp"
    smtp = next(r for r in found if r.protocol == "SMTP")
    assert smtp.src == "pve:home:101" and smtp.dst == "any" and smtp.name == "SMTP"
    # Addresses, aliases and IP sets stay as written; the node's rules are about the node.
    ssh = next(r for r in found if r.protocol == "SSH")
    assert ssh.src == "+management" and ssh.dst == "pve:home:node:pve1"
    gui = next(r for r in found if r.ports == "8006")
    assert gui.src == "admin-pc" and gui.dst == "pve:home:node:pve1" and gui.name == "tcp 8006"


async def test_ids_are_unique_and_stable():
    view = await view_of(written())
    found, _ = firewall.rules(view, SOURCE_ID)
    assert len({r.id for r in found}) == len(found)
    assert found == firewall.rules(await view_of(written()), SOURCE_ID)[0]
    assert [r.id for r in found] == [
        f"{SOURCE_ID}:node:pve1:0",
        f"{SOURCE_ID}:cluster:pve1:0",
        f"{SOURCE_ID}:guest:pve:home:101:0:0",
        f"{SOURCE_ID}:guest:pve:home:101:0:1",
        f"{SOURCE_ID}:guest:pve:home:101:1",
        f"{SOURCE_ID}:guest:pve:home:101:2",
    ]
    assert all(r.source == "proxmox-firewall" for r in found)
    assert [r.source_id for r in found] == ["0", "0", "0:0", "0:1", "1", "2"]


async def test_read_403_part_is_gap():
    view = await view_of(written(), status={"/cluster/firewall/ipset": 403})
    assert view.gaps == ["ipsets"]
    assert view.ipsets == {} and view.aliases == {"admin-pc": "192.0.2.10"}
    assert len(firewall.rules(view, SOURCE_ID)[0]) == 6


async def test_unreadable_guest_is_a_gap_and_the_rest_is_read():
    view = await view_of(written(), status={"/nodes/pve1/qemu/101/firewall/rules": 403})
    assert view.gaps == ["guest pve:home:101"]
    assert [s.kind for s in view.scopes] == ["cluster", "node"]


def recorded() -> dict[str, Any]:
    found = json.loads((DATA / "recorded" / "proxmox-firewall-9.2.2.json").read_text())
    assert found.pop("_note").startswith("RECORDED from")
    return dict(found)


async def test_recorded_9_2_2():
    rec = recorded()
    data = {
        "/cluster/firewall/options": rec["cluster-fw-options"],
        "/cluster/firewall/rules": rec["cluster-fw-rules"],
        "/cluster/firewall/groups": rec["cluster-fw-groups"],
        "/cluster/firewall/aliases": rec["cluster-fw-aliases"],
        "/cluster/firewall/ipset": rec["cluster-fw-ipset"],
        "/cluster/resources": [
            {"id": "node/pve1", "type": "node", "node": "pve1", "status": "online"},
            {"id": "lxc/9506", "type": "lxc", "vmid": 9506, "node": "pve1", "name": "guest"},
            {"id": "qemu/9431", "type": "qemu", "vmid": 9431, "node": "pve1", "name": "guest"},
        ],
        "/nodes/pve1/firewall/options": rec["node-fw-options"],
        "/nodes/pve1/firewall/rules": rec["node-fw-rules"],
        "/nodes/pve1/lxc/9506/firewall/options": rec["guest-fw-options"],
        "/nodes/pve1/lxc/9506/firewall/rules": rec["guest-fw-rules"],
        "/nodes/pve1/qemu/9431/firewall/options": rec["vm-fw-options"],
        "/nodes/pve1/qemu/9431/firewall/rules": [],
        # The recording has no guest configurations: written by hand from the API
        # documentation (the network cards of a container and of a VM).
        "/nodes/pve1/lxc/9506/config": {"net0": "name=eth0,bridge=vmbr0,firewall=1,type=veth"},
        "/nodes/pve1/qemu/9431/config": {"net0": "virtio=BC:24:11:00:94:31,bridge=vmbr0"},
    }
    view = await view_of(data)
    assert view.gaps == []
    cluster, node, vm, guest = view.scopes
    assert cluster.enabled is rec["_expect"]["cluster_firewall_enabled"]
    assert node.enabled, "a node's firewall is on unless it says enable 0"
    assert guest.enabled and guest.name == "pve:home:9506"
    assert vm.enabled is False and (vm.policy_in, vm.policy_out) == ("DROP", "ACCEPT")
    found, gaps = firewall.rules(view, SOURCE_ID)
    assert gaps == []
    assert len(found) == rec["_expect"]["guest_9506_rules"]
    assert all(r.enabled is False for r in found)
    dns, reject, postgres = found
    assert dns.protocol == "DNS" and dns.action == RuleAction.DROP and dns.src == guest.name
    assert reject.src == "+p0set" and reject.action == RuleAction.DROP
    assert reject.name == "disabled reject"
    assert postgres.src == "p0net" and postgres.ports == "5432" and postgres.protocol == "tcp"


def test_missing_enable_means_off():
    scope = firewall.scope("cluster", "", {"digest": "da39a3ee5e6b4b0d3255bfef95601890afd80709"})
    assert scope.enabled is False
    assert (scope.policy_in, scope.policy_out) == ("DROP", "ACCEPT")
    assert firewall.scope("guest", "pve:home:1", {}).enabled is False
    assert firewall.scope("node", "pve1", {}).enabled is True
    assert firewall.scope("node", "pve1", {"enable": 0}).enabled is False


def nodes(two: dict[str, Any], pve2: dict[str, Any]) -> dict[str, Any]:
    """The written answers with a second node, pve2, whose firewall options are `pve2`."""
    resources = [*two["/cluster/resources"],
                 {"id": "node/pve2", "type": "node", "node": "pve2", "status": "online"}]  # fmt: skip
    return {**two, "/cluster/resources": resources, "/nodes/pve2/firewall/options": pve2,
            "/nodes/pve2/firewall/rules": []}  # fmt: skip


async def test_datacenter_rules_apply_on_each_node_after_its_own():
    found, _ = firewall.rules(await view_of(nodes(on(written()), {"enable": 0})), SOURCE_ID)
    hosts = [(r.id.removeprefix(f"{SOURCE_ID}:"), r.dst, r.enabled) for r in found[:3]]
    assert hosts == [
        ("node:pve1:0", "pve:home:node:pve1", True),
        ("cluster:pve1:0", "pve:home:node:pve1", True),
        # The firewall of pve2 is off: the datacenter's rules are not applied there.
        ("cluster:pve2:0", "pve:home:node:pve2", False),
    ]


async def test_guest_rules_apply_only_through_a_network_card_that_uses_the_firewall():
    data = on(written())
    data["/nodes/pve1/qemu/101/config"] = {"net0": "virtio=BC:24:11:00:01:01,bridge=vmbr0"}
    view = await view_of(data)
    guest = view.scopes[-1]
    assert guest.enabled and guest.nic is False
    found, _ = firewall.rules(view, SOURCE_ID)
    assert not [r for r in found if r.id.startswith(f"{SOURCE_ID}:guest:") and r.enabled]
    # One card of several is enough; a container's card is written the same way.
    assert firewall.nic_firewall({"net0": "virtio=x,bridge=vmbr0",
                                  "net1": "name=eth1,bridge=vmbr1,firewall=1,type=veth"})  # fmt: skip
    assert not firewall.nic_firewall({"net0": "name=eth0,bridge=vmbr0,firewall=0"})


async def test_a_guest_whose_configuration_cannot_be_read_is_a_gap():
    view = await view_of(written(), status={"/nodes/pve1/qemu/101/config": 403})
    assert view.gaps == ["guest pve:home:101"]


async def test_forward_rules_are_a_gap_not_read_as_inbound():
    data = on(written())
    data["/nodes/pve1/firewall/rules"] = [
        *data["/nodes/pve1/firewall/rules"],
        {"pos": 1, "type": "forward", "action": "ACCEPT", "dest": "10.0.0.0/8", "enable": 1},
    ]
    found, gaps = firewall.rules(await view_of(data), SOURCE_ID)
    assert not [r for r in found if r.dst == "10.0.0.0/8"]
    assert gaps == ["forward rules pve:home:node:pve1"]
