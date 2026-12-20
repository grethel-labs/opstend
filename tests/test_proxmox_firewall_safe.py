"""The proof that turning the Proxmox firewall on keeps the management access open:
which flows the rules (a node's first, then the datacenter's, then the policy) accept,
and what OpsTend adds when they do not."""

from __future__ import annotations

from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_safe import (
    IPSET,
    Needs,
    blocked_text,
    management_change,
    prove,
)
from opstend.proxmox.firewall_write import make_plan, target_of

NEEDS = Needs(
    people=["192.168.1.0/24"],
    nodes=["10.0.0.5"],
    members=["10.0.0.2"],
    web_ports=[8443],
    cluster_port=47471,
)


def dc(rules=(), options=None, **sets) -> Level:
    return Level({"policy_in": "DROP", **(options or {})}, list(rules), **sets)


def accept(**kw):
    return {"type": "in", "action": "ACCEPT", "enable": 1, **kw}


def drop(**kw):
    return {"type": "in", "action": "DROP", "enable": 1, **kw}


def test_with_no_rules_the_default_policy_drops_everything_that_matters():
    blocked = prove(NEEDS, {"n1": []}, dc())
    assert {b.proto for b in blocked} == {"tcp"}
    assert {b.source for b in blocked} == {"192.168.1.0/24", "10.0.0.5", "10.0.0.2"}
    assert all("policy" in b.reason for b in blocked)
    assert any(b.source == "192.168.1.0/24" and b.ports == "22" for b in blocked)
    assert "tcp 22 on n1: the policy drops" in blocked_text(blocked)


def test_the_change_that_opens_it_proves_itself():
    level = dc()
    change = management_change(NEEDS, level).checked()
    target = target_of(level, change)
    assert [m["cidr"] for m in target.ipsets[IPSET]] == ["10.0.0.2", "10.0.0.5", "192.168.1.0/24"]
    assert target.rules[0]["source"] == f"+{IPSET}"
    assert prove(NEEDS, {"n1": []}, target) == []


def test_a_cluster_adds_the_corosync_and_migration_ports_and_a_vpn_the_open_udp_port():
    needs = NEEDS.model_copy(update={"members": ["10.0.0.2", "10.0.0.3"], "vpn_port": 51820})
    assert prove(needs, {"n1": []}, target_of(dc(), management_change(needs, dc()))) == []
    plain = management_change(needs, dc())
    ports = {r["proto"]: r["dport"] for r in plain.add_rules if "source" in r}
    assert "60000:60050" in ports["tcp"] and ports["udp"] == "5404:5412"
    vpn = next(r for r in plain.add_rules if r.get("dport") == "51820")
    assert "source" not in vpn  # WireGuard peers come from anywhere


def test_a_node_rule_before_the_datacenters_can_drop_what_the_datacenter_accepts():
    target = target_of(dc(), management_change(NEEDS, dc()).checked())
    node = [drop(source="10.0.0.5", proto="tcp", dport="22", comment="no ssh")]
    blocked = prove(NEEDS, {"n1": node}, target)
    assert [(b.source, b.ports) for b in blocked] == [("10.0.0.5", "22")]
    assert "a rule drops it" in blocked[0].reason


def test_a_rule_that_may_apply_is_never_counted_as_allowing_and_a_drop_that_may_apply_blocks():
    needs = Needs(people=["192.168.1.7"])
    # An accept for an alias nobody knows may or may not cover the address: no proof.
    unknown = dc([accept(source="mystery", proto="tcp", dport="22,8006,3128,5900:5999")])
    assert prove(needs, {"n": []}, unknown)
    # A drop for a range that touches the address: it may drop it.
    overlap = dc([drop(source="192.168.1.0-192.168.1.9"), accept(proto="tcp")])
    assert prove(needs, {"n": []}, overlap)
    # The same accept with a known alias proves it.
    known = dc(
        [accept(source="admins", proto="tcp", dport="22,8006,3128,5900:5999")],
        aliases={"admins": {"cidr": "192.168.1.0/24", "comment": ""}},
    )
    assert prove(needs, {"n": []}, known) == []


def test_ip_sets_groups_macros_and_ranges_count():
    needs = Needs(people=["192.168.1.7"])
    sets = {"lan": [{"cidr": "192.168.1.0/24", "nomatch": False, "comment": ""}]}
    group = {"admin": [accept(source="+lan", proto="tcp", dport="22,8006,3128,5900:5999")]}
    rules = [{"type": "group", "action": "admin", "enable": 1}]
    assert prove(needs, {"n": []}, dc(rules, ipsets=sets, groups=group)) == []
    # A group that is off, or a rule that is off, accepts nothing.
    off = [{"type": "group", "action": "admin", "enable": 0}]
    assert prove(needs, {"n": []}, dc(off, ipsets=sets, groups=group))
    ssh = accept(source="192.168.1.0-192.168.1.20", macro="SSH")
    assert {b.ports for b in prove(needs, {"n": []}, dc([ssh]))} >= {"8006"}
    assert "22" not in {b.ports for b in prove(needs, {"n": []}, dc([ssh]))}
    # A member that is "not" makes it uncertain.
    sets["lan"].append({"cidr": "192.168.1.7", "nomatch": True, "comment": ""})
    assert prove(needs, {"n": []}, dc(rules, ipsets=sets, groups=group))


def test_proxmoxs_own_management_ip_set_keeps_its_ports_open():
    needs = Needs(people=["192.168.1.7"])
    sets = {"management": [{"cidr": "192.168.1.0/24", "nomatch": False, "comment": ""}]}
    blocked = prove(needs, {"n": []}, dc(ipsets=sets))
    assert blocked == []  # 22, 8006, 3128 and VNC come from the set, nothing else is asked


def test_a_policy_of_accept_needs_no_rule_and_a_node_that_is_off_is_not_checked():
    assert prove(NEEDS, {"n1": []}, dc(options={"policy_in": "ACCEPT"})) == []
    assert prove(NEEDS, {"n1": []}, dc(), only=set()) == []


def test_adding_the_management_rules_twice_changes_nothing_the_second_time():
    level = dc()
    first = target_of(level, management_change(NEEDS, level).checked())
    second = target_of(first, management_change(NEEDS, first).checked())
    assert make_plan(Place("cluster"), first, second).empty
