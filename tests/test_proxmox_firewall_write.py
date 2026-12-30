"""Writing the Proxmox firewall: what a change turns into, as calls and as a preview, and
that the calls are idempotent. The Proxmox in these tests keeps its firewall in memory
(`pve_firewall_fake`)."""

from __future__ import annotations

import pytest

from opstend.proxmox import firewall
from opstend.proxmox.firewall import Place
from opstend.proxmox.firewall_write import (
    Change,
    ChangeError,
    apply,
    clean_rule,
    make_plan,
    plan_of,
    target_of,
)
from pve_firewall_fake import FakePve

GUEST = Place("guest", "cn-1", 9740, "lxc")
CLUSTER = Place("cluster")


def accept(**kw):
    ports = {"proto": "tcp"} if "dport" in kw else {}
    return {"type": "in", "action": "ACCEPT", **ports, **kw}


async def made(fake: FakePve, place: Place, change: Change):
    pve = fake.client()
    plan, _ = await plan_of(pve, place, change.checked())
    await apply(pve, [*plan.ops, *plan.enable])
    return plan


def test_a_rule_read_and_a_rule_asked_for_are_the_same_rule():
    read = {"type": "in", "action": "ACCEPT", "dport": "80", "proto": "tcp", "pos": 3,
            "digest": "x", "enable": 1, "ipversion": 4, "log": "nolog"}  # fmt: skip
    asked = {"type": "IN", "action": "ACCEPT", "proto": "tcp", "dport": 80}
    assert firewall.normal_rule(read) == clean_rule(asked)
    # Off stays off; a missing `enable` is on.
    assert clean_rule({**asked, "enable": False})["enable"] == 0
    assert clean_rule(asked)["enable"] == 1


@pytest.mark.parametrize(
    "rule",
    [
        {"type": "sideways", "action": "ACCEPT"},
        {"type": "in", "action": "ALLOW"},
        {"type": "in", "action": "ACCEPT", "dport": "80; rm -rf /"},
        {"type": "in", "action": "ACCEPT", "colour": "red"},
        {"type": "in", "action": "ACCEPT", "dport": "80"},  # a port needs a protocol
        {"type": "in", "action": "ACCEPT", "comment": "line\nbreak"},
        {"type": "in", "action": "ACCEPT", "comment": "line\x85break"},
        {"type": "in", "action": "ACCEPT", "comment": "line\u2028break"},
        {"type": "in", "action": "ACCEPT", "source": "a b"},
    ],
)
def test_a_rule_proxmox_would_not_understand_is_refused_before_anything_is_planned(rule):
    with pytest.raises(ChangeError):
        clean_rule(rule)


def test_options_are_checked_per_level():
    Change(scope="guest", name="pve:home:9740", options={"enable": 1, "ipfilter": 1}).checked()
    for scope, name, options in (
        ("guest", "pve:home:9740", {"nosmurfs": 1}),  # a node option
        ("cluster", "", {"policy_in": "ALLOW"}),
        ("cluster", "", {"enable": 2}),
        ("node", "cn-1", {"log_level_in": "loud"}),
    ):
        with pytest.raises(ChangeError):
            Change(scope=scope, name=name, options=options).checked()
    with pytest.raises(ChangeError):
        Change(scope="cluster", name="cn-1").checked()  # the datacenter has no name
    with pytest.raises(ChangeError):
        Change(scope="node", name="cn-1", aliases={"a": "10.0.0.1"}).checked()


async def test_a_guest_gets_options_and_rules_and_a_second_run_changes_nothing():
    fake = FakePve()
    change = Change(
        scope="guest",
        name="pve:home:9740",
        options={"enable": 1, "policy_in": "DROP", "policy_out": "DROP"},
        rules=[accept(proto="tcp", dport="8080", comment="web"), accept(source="10.0.0.0/8")],
    )
    plan = await made(fake, GUEST, change)
    base = GUEST.base
    assert plan.enabling and [op.method for op in plan.ops] == [
        "post",
        "post",
        "put",
    ]
    assert fake.level(base).options == {"enable": "1", "policy_in": "DROP", "policy_out": "DROP"}
    # Proxmox puts a new rule at the top: the second goes down to its place by `moveto`.
    assert plan.ops[2].data == {"moveto": "2"}
    assert [r.get("dport") for r in fake.level(base).rules] == ["8080", None]
    # The preview names every line.
    text = "\n".join(plan.lines)
    assert "+ 1: in ACCEPT tcp port 8080  # web" in text
    assert "enable: off (not set)  =>  on" in text
    again = await made(fake, GUEST, change)
    assert again.empty
    assert not again.lines


async def test_rules_are_changed_in_place_and_the_extra_ones_deleted_from_the_end():
    fake = FakePve()
    place = GUEST
    first = Change(
        scope="guest",
        name="pve:home:9740",
        rules=[accept(dport="1"), accept(dport="2"), accept(dport="3", comment="old")],
    )
    await made(fake, place, first)
    fake.writes.clear()
    second = first.model_copy(update={"rules": [accept(dport="1"), accept(dport="22")]})
    plan = await made(fake, place, second)
    base = place.base
    assert [(m, p.removeprefix(base)) for m, p, _ in fake.writes] == [
        ("put", "/rules/1"),
        ("delete", "/rules/2"),
    ]
    assert [r["dport"] for r in fake.level(base).rules] == ["1", "22"]
    assert any(line.startswith("  ~ 2:") for line in plan.lines)
    # Dropping a field the new rule does not have takes it away (`delete`).
    third = first.model_copy(update={"rules": [accept(dport="1"), accept(dport="22")]})
    assert (await made(fake, place, third)).empty
    only = first.model_copy(update={"rules": [accept(dport="1"), {"type": "in", "action": "DROP"}]})
    await made(fake, place, only)
    assert "dport" not in fake.level(base).rules[1]


async def test_added_rules_are_added_once_and_may_go_first():
    fake = FakePve()
    await made(fake, GUEST, Change(scope="guest", name="pve:home:9740", rules=[accept(dport="1")]))
    add = Change(
        scope="guest",
        name="pve:home:9740",
        add_rules=[accept(dport="1"), {**accept(dport="9"), "first": True}],
    )
    await made(fake, GUEST, add)
    assert [r["dport"] for r in fake.level(GUEST.base).rules] == ["9", "1"]
    assert (await made(fake, GUEST, add)).empty


async def test_removing_an_option_puts_proxmoxs_default_back():
    fake = FakePve()
    change = Change(scope="guest", name="pve:home:9740", options={"enable": 1, "dhcp": 1})
    await made(fake, GUEST, change)
    plan = await made(
        fake, GUEST, Change(scope="guest", name="pve:home:9740", options={"dhcp": None})
    )
    assert fake.level(GUEST.base).options == {"enable": "1"}
    assert not plan.enabling


async def test_aliases_and_ip_sets_are_made_before_rules_use_them_and_removed_after():
    fake = FakePve()
    change = Change(
        scope="guest",
        name="pve:home:9740",
        aliases={"proxy": "10.0.0.5"},
        ipsets={"ipfilter-net0": ["10.0.0.9", "!10.0.0.10"]},
        add_rules=[{"type": "out", "action": "ACCEPT", "dest": "proxy"}],
    )
    plan = await made(fake, GUEST, change)
    paths = [op.path.removeprefix(GUEST.base) for op in plan.ops]
    assert paths == ["/aliases", "/ipset", "/ipset/ipfilter-net0", "/ipset/ipfilter-net0", "/rules"]
    assert fake.level(GUEST.base).aliases["proxy"]["cidr"] == "10.0.0.5"
    assert (await made(fake, GUEST, change)).empty
    # A member that goes, a whole set and an alias that go: the rules first.
    gone = Change(
        scope="guest",
        name="pve:home:9740",
        aliases={"proxy": None},
        ipsets={"ipfilter-net0": None},
        rules=[],
    )
    plan = await made(fake, GUEST, gone)
    order = [(op.method, op.path.removeprefix(GUEST.base)) for op in plan.ops]
    assert order[0] == ("delete", "/rules/0")
    assert set(order[1:]) == {("delete", "/aliases/proxy"), ("delete", "/ipset/ipfilter-net0")}
    assert not fake.level(GUEST.base).ipsets and not fake.level(GUEST.base).aliases


async def test_ip_set_members_are_added_and_removed_one_by_one_with_the_slash_escaped():
    fake = FakePve()
    set_ = Change(scope="cluster", ipsets={"mgmt": ["10.0.0.0/8", "192.0.2.1"]})
    await made(fake, CLUSTER, set_)
    fake.writes.clear()
    await made(fake, CLUSTER, Change(scope="cluster", ipsets={"mgmt": ["192.0.2.1"]}))
    assert fake.writes[0][0] == "delete"
    assert fake.writes[0][1].endswith("/ipset/mgmt/10.0.0.0%2F8")
    assert [m["cidr"] for m in fake.level("/cluster/firewall").ipsets["mgmt"]] == ["192.0.2.1"]


async def test_security_groups_are_made_with_their_rules():
    fake = FakePve()
    change = Change(
        scope="cluster",
        groups={"web": [accept(proto="tcp", dport="443"), accept(proto="tcp", dport="80")]},
        add_rules=[{"type": "group", "action": "web", "enable": 1}],
    )
    plan = await made(fake, CLUSTER, change)
    level = fake.level("/cluster/firewall")
    assert [r["dport"] for r in level.groups["web"]] == ["443", "80"]
    assert level.rules == [{"type": "group", "action": "web", "enable": "1"}]
    assert any("web" in line for line in plan.lines)
    assert (await made(fake, CLUSTER, change)).empty


async def test_the_enabling_calls_are_kept_apart_and_come_last():
    fake = FakePve()
    change = Change(
        scope="cluster",
        options={"enable": 1, "policy_in": "DROP"},
        add_rules=[accept(dport="22")],
    )
    pve = fake.client()
    plan, _ = await plan_of(pve, CLUSTER, change.checked())
    assert plan.enabling
    assert [op.path for op in plan.ops] == ["/cluster/firewall/rules"]
    assert [op.path for op in plan.enable] == ["/cluster/firewall/options"]
    assert plan.options == {"enable": (None, "1"), "policy_in": (None, "DROP")}


async def test_a_node_counts_as_on_until_it_is_turned_off():
    # Proxmox: a node's `enable` is on when missing, so turning the options on that
    # already say "on" is not an enabling, and turning one that said 0 on is.
    fake = FakePve()
    node = Place("node", "cn-1")
    plan, _ = await plan_of(
        fake.client(), node, Change(scope="node", name="cn-1", options={"nosmurfs": 1}).checked()
    )
    assert not plan.enabling
    fake.level(node.base).options["enable"] = "0"
    plan, _ = await plan_of(
        fake.client(), node, Change(scope="node", name="cn-1", options={"enable": 1}).checked()
    )
    assert plan.enabling


async def test_rolling_back_is_the_same_function_with_the_earlier_state_as_target():
    fake = FakePve()
    place = GUEST
    pve = fake.client()
    await made(fake, place, Change(scope="guest", name="pve:home:9740", rules=[accept(dport="1")]))
    before = await firewall.read_level(pve, place)
    await made(
        fake,
        place,
        Change(
            scope="guest",
            name="pve:home:9740",
            options={"enable": 1},
            rules=[accept(dport="2"), accept(dport="3")],
        ),
    )
    now = await firewall.read_level(pve, place)
    back = make_plan(place, now, before)
    await apply(pve, [*back.ops, *back.enable])
    assert await firewall.read_level(pve, place) == before


def test_target_of_changes_nothing_in_what_it_was_given():
    level = firewall.Level({"enable": "0"}, [accept(dport="1") | {"enable": 1}])
    change = Change(scope="guest", name="x", options={"enable": 1}, add_rules=[accept(dport="2")])
    target = target_of(level, change.checked())
    assert level.options == {"enable": "0"} and len(level.rules) == 1
    assert target.options == {"enable": "1"} and len(target.rules) == 2
