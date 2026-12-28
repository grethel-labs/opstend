"""The way out of a Proxmox container keeps to the network rules: with the internet, this
server and the local network are dropped, after the name servers and the ways it was given."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from opstend.core.store import Store
from opstend.proxmox import firewall_write, lxc_guest
from opstend.workloads import guest_network, plan
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.backends.proxmox_lxc import guest_change
from opstend.workloads.isolation import PRIVATE_4, PRIVATE_6

FACTS: dict[str, Any] = {
    "address": "192.168.1.50",
    "peers": ["192.168.1.51"],
    "host_addresses": ["192.168.1.10"],
    "proxy": None,
    "internet": True,
    "lan": False,
    "nameservers": ["192.168.1.1"],
    "server_addresses": ["192.168.1.10", "2001:db8::10"],
    "direct": [["192.168.1.20", 636]],
    "ports": [],
}


def out(rules: list[dict[str, Any]]) -> list[tuple[str, str]]:
    return [(r["action"], r["dest"]) for r in rules if r["type"] == "out"]


def test_internet_without_lan_drops_the_local_network_after_what_is_needed() -> None:
    change = guest_change("c", 100, FACTS)
    assert change.options["policy_out"] == "ACCEPT"
    assert out(change.rules or []) == [
        ("ACCEPT", "192.168.1.51"),
        ("ACCEPT", "192.168.1.1"),
        ("ACCEPT", "192.168.1.1"),
        ("ACCEPT", "192.168.1.20"),
        ("DROP", "192.168.1.10"),
        ("DROP", "2001:db8::10"),
        ("DROP", PRIVATE_4.replace(" ", "")),
        ("DROP", PRIVATE_6.replace(" ", "")),
    ]


def test_with_lan_only_the_server_is_dropped() -> None:
    rules = guest_change("c", 100, {**FACTS, "lan": True}).rules or []
    assert [d for a, d in out(rules) if a == "DROP"] == ["192.168.1.10", "2001:db8::10"]


@pytest.mark.parametrize("lan", [False, True])
@pytest.mark.parametrize("proxy", [None, "192.168.1.60"])  # none, allowlist
def test_without_the_internet_everything_else_is_dropped_by_the_policy(
    lan: bool, proxy: str | None
) -> None:
    facts = {**FACTS, "internet": False, "lan": lan, "proxy": proxy, "direct": []}
    change = guest_change("c", 100, facts)
    assert change.options["policy_out"] == "DROP"
    expected = [("ACCEPT", a) for a in ([proxy] if proxy else []) + FACTS["peers"]]
    assert out(change.rules or []) == expected


def test_many_long_addresses_still_make_rules_the_firewall_takes() -> None:
    long = [f"fe80::aaaa:bbbb:cccc:{n:04x}" for n in range(1, 10)]
    for rule in lxc_guest.way_out_rules({**FACTS, "server_addresses": long}):
        assert firewall_write.clean_rule(rule)


def test_the_file_a_guest_starts_with_is_closed_too() -> None:
    text = lxc_guest.firewall_text(
        address="192.168.1.50", host_addresses=["192.168.1.10"], internet=True, facts=FACTS
    )
    lines = text.splitlines()
    peer = lines.index("OUT ACCEPT -dest 192.168.1.51 -log nolog")
    dns = lines.index("OUT ACCEPT -dest 192.168.1.1 -p udp -dport 53 -log nolog")
    drop = lines.index(f"OUT DROP -dest {PRIVATE_4.replace(' ', '')} -log nolog")
    assert peer < drop and dns < drop


@pytest.mark.parametrize("deny", [False, True])
def test_the_proxy_refuses_the_local_network_after_the_ways(deny: bool) -> None:
    lines = plan.squid_config(["a.example"], [("192.168.1.20", 80)], deny_local=deny).splitlines()
    assert ("http_access deny local_net" in lines) is deny
    if deny:
        way = lines.index("http_access allow way0 way0_port")
        assert way < lines.index("http_access deny local_net")
        assert lines.index("http_access deny local_net") < lines.index("http_access allow allowed")


class Pve:
    """The rules of one guest as Proxmox keeps them: a new one goes on top, `moveto` N puts
    a rule before the one at N."""

    cluster = "c"

    def __init__(self, rules: list[dict[str, Any]], fail_at: int = 0) -> None:
        self.rules = [dict(r) for r in rules]
        self.calls = 0
        self.fail_at = fail_at
        self.seen: list[list[dict[str, Any]]] = []
        # A rule somebody else puts on top right before this call.
        self.meanwhile: tuple[int, dict[str, Any]] | None = None

    def _digest(self) -> str:
        return str(hash(json.dumps(self.rules, sort_keys=True)))

    def _call(self, data: dict[str, str]) -> None:
        self.calls += 1
        if self.meanwhile and self.meanwhile[0] == self.calls:
            self.rules.insert(0, dict(self.meanwhile[1]))
        if data.pop("digest", None) not in (None, self._digest()):
            raise RuntimeError("detected modified configuration")
        if self.calls == self.fail_at:
            raise RuntimeError("the call failed")

    async def get(self, _path: str) -> list[dict[str, Any]]:
        digest = self._digest()
        return [{**r, "pos": i, "digest": digest} for i, r in enumerate(self.rules)]

    async def post(self, _path: str, **data: str) -> None:
        self._call(data)
        self.rules.insert(0, dict(data))
        self.seen.append([dict(r) for r in self.rules])

    async def put(self, path: str, **data: str) -> None:
        self._call(data)
        pos = int(path.rsplit("/", 1)[1])
        if "moveto" in data:
            rule, to = self.rules.pop(pos), int(data["moveto"])
            self.rules.insert(to - 1 if to > pos else to, rule)
        else:
            self.rules[pos].update(data)
        self.seen.append([dict(r) for r in self.rules])

    async def delete(self, path: str, **data: str) -> None:
        self._call(data)
        self.rules.pop(int(path.rsplit("/", 1)[1]))
        self.seen.append([dict(r) for r in self.rules])


MINE = {"type": "out", "action": "ACCEPT", "dest": "192.168.1.99", "enable": 1}
PEER = {
    "type": "out", "action": "ACCEPT", "dest": "192.168.1.51", "enable": 1,
    "comment": "OpsTend: application",
}  # fmt: skip


def dropped(rules: list[dict[str, Any]]) -> set[str]:
    return {r["dest"] for r in rules if r["action"] == "DROP" and str(r.get("enable", 1)) == "1"}


def plain(rules: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{k: str(v) for k, v in r.items()} for r in rules]


async def test_fit_keeps_a_persons_rule_and_writes_only_when_something_differs() -> None:
    pve = Pve([MINE, PEER])
    facts = {**FACTS, "direct": []}
    assert await guest_network.fit(pve, "n", 100, facts) is True  # type: ignore[arg-type]
    assert plain(pve.rules[:2]) == plain([MINE, PEER])
    assert [r["action"] for r in pve.rules[2:]].count("DROP") == 4
    calls = pve.calls
    assert await guest_network.fit(pve, "n", 100, facts) is False  # type: ignore[arg-type]
    assert pve.calls == calls
    # A further address of the server is no news about the local network.
    more = {**facts, "server_addresses": [*FACTS["server_addresses"], "192.168.1.11"]}
    assert await guest_network.fit(pve, "n", 100, more) is False  # type: ignore[arg-type]
    assert "192.168.1.10,192.168.1.11" in dropped(pve.rules)
    # Switching the local network on takes its drops away again.
    assert await guest_network.fit(pve, "n", 100, {**facts, "lan": True}) is False  # type: ignore[arg-type]
    assert not any(r.get("comment") == lxc_guest.LOCAL_NETWORK for r in pve.rules)


async def test_at_no_step_less_is_dropped_than_before_and_after() -> None:
    facts = {**FACTS, "direct": []}
    start = Pve([PEER])
    await guest_network.fit(start, "n", 100, facts)  # type: ignore[arg-type]
    before = start.rules
    after = {**facts, "nameservers": ["192.168.1.2"], "server_addresses": ["192.168.1.11"]}
    done = Pve(before)
    await guest_network.fit(done, "n", 100, after)  # type: ignore[arg-type]
    both = dropped(before) & dropped(done.rules)
    assert both and all(both <= dropped(state) for state in done.seen)
    for n in range(1, done.calls + 1):
        broken = Pve(before, fail_at=n)
        with pytest.raises(RuntimeError):
            await guest_network.fit(broken, "n", 100, after)  # type: ignore[arg-type]
        assert both <= dropped(broken.rules)
        # The next time it is finished.
        broken.fail_at = 0
        await guest_network.fit(broken, "n", 100, after)  # type: ignore[arg-type]
        assert plain(broken.rules) == plain(done.rules)


async def test_a_rule_added_meanwhile_is_never_hit_in_anothers_place() -> None:
    facts = {**FACTS, "direct": []}
    start = Pve([MINE, PEER])
    await guest_network.fit(start, "n", 100, facts)  # type: ignore[arg-type]
    before = start.rules
    after = {**facts, "server_addresses": ["192.168.1.11"]}
    done = Pve(before)
    await guest_network.fit(done, "n", 100, after)  # type: ignore[arg-type]
    other = {"type": "out", "action": "ACCEPT", "dest": "192.168.1.77", "enable": 1}
    for n in range(1, done.calls + 1):
        pve = Pve(before)
        pve.meanwhile = (n, other)
        with pytest.raises(RuntimeError):
            await guest_network.fit(pve, "n", 100, after)  # type: ignore[arg-type]
        assert dropped(before) & dropped(done.rules) <= dropped(pve.rules)
        await guest_network.fit(pve, "n", 100, after)  # type: ignore[arg-type]
        others = [r for r in pve.rules if not str(r.get("comment", "")).startswith("OpsTend")]
        assert plain(others) == plain([other, MINE])
        assert dropped(pve.rules) == dropped(done.rules)


async def test_nothing_goes_out_until_all_rules_of_a_new_guest_are_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[Any] = []
    fail = [0]

    async def apply_now(_pve: Any, change: Any) -> None:
        made.append((change.options.get("policy_out"), change.rules is not None))
        if len(made) == fail[0]:
            raise RuntimeError("the call failed")

    monkeypatch.setattr(proxmox_lxc.firewall_job, "apply_now", apply_now)
    change = guest_change("c", 100, FACTS)
    await proxmox_lxc.make_closed(None, change)  # type: ignore[arg-type]
    assert made == [("DROP", False), ("DROP", True), ("ACCEPT", False)]
    for fail[0] in (2, 3):
        made.clear()
        with pytest.raises(RuntimeError):
            await proxmox_lxc.make_closed(None, change)  # type: ignore[arg-type]
        assert "ACCEPT" not in [policy for policy, _ in made[:-1]]


async def test_the_page_says_for_a_while_that_the_local_network_was_closed(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.db")

    async def write(command: dict[str, Any]) -> None:
        store.apply(command)

    store.put("workload", "app", {"id": "app", "created_at": "2026-01-01T00:00:00Z"})
    await guest_network._keep(store, write, "app", True, "")
    assert "May reach devices" in guest_network.notes(store, "app")[0]
    await guest_network._keep(store, write, "app", False, "The firewall is off.")
    assert len(guest_network.notes(store, "app")) == 2  # still closed late, and open now
    await guest_network._keep(store, write, "app", False, "")
    later = time.time() + guest_network.CLOSED_FOR + 1
    assert guest_network.notes(store, "app", later) == []
    # Installed again under the same name: not its news.
    store.put("workload", "app", {"id": "app", "created_at": "2026-02-02T00:00:00Z"})
    assert guest_network.notes(store, "app") == []
