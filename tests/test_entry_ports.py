"""The firewall of a Proxmox container follows what is published."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from opstend.adapters.runner import Result, Runner
from opstend.workloads import entry_ports
from opstend.workloads.backends import CONTEXT, proxmox_lxc
from opstend.workloads.backends.proxmox_lxc import ENTRY, OPEN

FACTS = {
    "address": "192.0.2.30",
    "peers": [],
    "host_addresses": [],
    "proxy": None,
    "internet": True,
    "ports": [{"port": 80, "protocol": "tcp"}, {"port": 81, "protocol": "tcp"}],
}


def published(change: Any) -> dict[str, dict[str, Any]]:
    return {r["dport"]: r for r in change.rules if r.get("comment") in (OPEN, ENTRY)}


def test_a_new_guest_keeps_only_the_published_port_to_the_server() -> None:
    change = proxmox_lxc.guest_change(
        "lab", 1, FACTS, frozenset({("tcp", 80)}), ["192.0.2.2", "192.0.2.3"]
    )
    rules = published(change)
    assert rules["80"]["source"] == "192.0.2.2,192.0.2.3" and rules["80"]["comment"] == ENTRY
    assert "source" not in rules["81"] and rules["81"]["comment"] == OPEN


def test_without_the_address_of_the_server_nothing_is_narrowed() -> None:
    change = proxmox_lxc.guest_change("lab", 1, FACTS, frozenset({("tcp", 80)}), [])
    assert "source" not in published(change)["80"]


class Routes(Runner):
    def __init__(self, out: str = '[{"prefsrc": "192.0.2.2"}]', code: int = 0) -> None:
        self.out, self.code = out, code

    async def run(self, argv: list[str], **_: Any) -> Result:
        return Result(argv, self.code, self.out, "")


def test_the_server_is_where_its_route_to_the_guest_starts() -> None:
    found = asyncio.run(proxmox_lxc.server_sources(Routes(), "192.0.2.30", ["192.0.2.3", ""]))
    assert found == ["192.0.2.2", "192.0.2.3"]
    assert asyncio.run(proxmox_lxc.server_sources(Routes("", 1), "192.0.2.30", [])) == []


class Pve:
    def __init__(self, rules: list[dict[str, Any]], off: str = "", keep: bool = True) -> None:
        self.rules = [dict(r) for r in rules]
        self.off, self.keep = off, keep
        self.puts: list[tuple[str, dict[str, Any]]] = []
        self.version = 0
        self.inserted: dict[str, Any] | None = None  # added by a person before our write

    async def get(self, path: str, **_: Any) -> Any:
        if path.endswith("/rules"):
            return [{**r, "pos": n, "digest": str(self.version)} for n, r in enumerate(self.rules)]
        if path.endswith("/config"):
            net = "name=eth0,bridge=vmbr0"
            return {"net0": net if self.off == "card" else net + ",firewall=1"}
        level = "cluster" if path.startswith("/cluster") else "guest"
        return {"enable": 0 if self.off == level else 1}

    async def put(self, path: str, **data: Any) -> Any:
        if self.inserted:
            self.rules.insert(0, self.inserted)
            self.inserted = None
            self.version += 1
        if data.pop("digest") != str(self.version):
            raise RuntimeError("detected modified configuration")
        self.puts.append((path, data))
        if not self.keep:
            return
        rule = self.rules[int(path.rsplit("/", 1)[1])]
        if data.pop("delete", "") == "source":
            rule.pop("source")
        rule.update(data)
        self.version += 1


def rule(dport: str, comment: str = OPEN, **more: Any) -> dict[str, Any]:
    return {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": dport,
            "comment": comment, "enable": 1, **more}  # fmt: skip


FOREIGN = {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "80", "comment": "mine"}


def test_only_our_rules_of_published_ports_change_and_in_place() -> None:
    pve = Pve([FOREIGN, rule("80"), rule("81")])
    asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
    assert [p for p, _ in pve.puts] == ["/nodes/n/lxc/7/firewall/rules/1"]
    assert pve.rules[1]["source"] == "192.0.2.2" and pve.rules[1]["comment"] == ENTRY
    assert "source" not in pve.rules[0] and "source" not in pve.rules[2]


def test_a_port_that_is_no_longer_published_opens_again() -> None:
    pve = Pve([rule("80", ENTRY, source="192.0.2.2"), rule("81", source="192.0.2.9")])
    asyncio.run(entry_ports.set_rules(pve, "n", 7, set(), []))
    assert "source" not in pve.rules[0] and pve.rules[0]["comment"] == OPEN
    assert pve.rules[1]["source"] == "192.0.2.9"  # narrowed by a person: theirs


def test_nothing_is_written_when_it_already_fits() -> None:
    pve = Pve([rule("80", ENTRY, source="192.0.2.2")])
    asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
    assert not pve.puts


def test_a_change_that_does_not_read_back_fails() -> None:
    pve = Pve([rule("80")], keep=False)
    try:
        asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
    except entry_ports.Failed:
        return
    raise AssertionError("no failure")


def test_every_switch_that_keeps_the_rules_from_applying_is_named() -> None:
    for off in ("cluster", "guest", "card"):
        assert asyncio.run(entry_ports.switched_off(Pve([], off), "n", 7))
    assert asyncio.run(entry_ports.switched_off(Pve([]), "n", 7)) == ""


def test_a_deploy_asks_what_is_published_and_narrows_at_once(monkeypatch: Any) -> None:
    monkeypatch.setitem(CONTEXT, "entry_only", lambda w: {(f"{w}-server", "tcp", 80)})
    seen: list[Any] = []

    async def apply_now(pve: Any, change: Any) -> None:
        seen.append(change)

    monkeypatch.setattr(proxmox_lxc.firewall_job, "apply_now", apply_now)

    class Cluster:
        cluster = "lab"

    backend = proxmox_lxc.backend({})

    async def pve_of(node: str, vmid: int) -> Any:
        return Cluster()

    monkeypatch.setattr(backend, "pve_of", pve_of)
    answer = json.dumps({"node": "n", "units": {"web-server": {"vmid": 7, "firewall": FACTS}}})
    asyncio.run(backend.make_firewalls(answer, "web", Routes()))
    assert published(seen[0])["80"]["source"] == "192.0.2.2"
    assert "source" not in published(seen[0])["81"]


def test_publishing_is_refused_beforehand_where_the_firewall_is_off(monkeypatch: Any) -> None:
    from opstend.entry import service as entry_service
    from opstend.workloads.models import Workload

    probe = {"firewall": {"datacenter": False}}
    w = {
        "id": "web", "name": "web", "runtime": "proxmox-lxc", "host_id": "h",
        "services": [{"name": "server", "image": "x", "ports": [{"container": 80, "exposure": "public"}]}],
    }  # fmt: skip

    class Stored:
        def get(self, kind: str, key: str) -> Any:
            return (
                Workload.model_validate(w).model_dump(mode="json")
                if kind == "workload"
                else {"probe": probe}
            )

    monkeypatch.setattr(entry_service, "entries", lambda *_: [object()])
    assert entry_ports.refusal(Stored(), {}, "web", "server", 80, "http")  # type: ignore[arg-type]
    probe["firewall"]["datacenter"] = True
    assert not entry_ports.refusal(Stored(), {}, "web", "server", 80, "http")  # type: ignore[arg-type]


def test_a_warning_is_told_in_the_language_of_its_reader() -> None:
    from opstend import i18n

    held: dict[str, str] = {}

    class Stored:
        def meta(self, key: str) -> str | None:
            return held.get(key)

    async def write(command: dict[str, Any]) -> None:
        held[command["key"]] = command["value"]

    said = [i18n.tr("The Proxmox firewall of the data centre is off.")]
    asyncio.run(entry_ports.keep_note(Stored(), write, "web", said))  # type: ignore[arg-type]
    found = entry_ports.notes(Stored(), "web")  # type: ignore[arg-type]
    assert "Rechenzentrums" in i18n.render(found[0].meta(), "de")  # type: ignore[attr-defined]
    asyncio.run(entry_ports.keep_note(Stored(), write, "web", []))  # type: ignore[arg-type]
    assert not entry_ports.notes(Stored(), "web")  # type: ignore[arg-type]


def test_a_port_that_is_not_kept_is_not_called_open_to_the_entry_only() -> None:
    from opstend.workloads.models import Workload
    from opstend.workloads.plan import isolation_summary

    w = Workload.model_validate(
        {"id": "web", "name": "web", "services": [
            {"name": "server", "image": "x", "ports": [{"container": 80, "exposure": "public"}]}]}
    )  # fmt: skip
    kept = " ".join(x["text"] for x in isolation_summary(w, "", ["a.example.com"]))
    beside = " ".join(x["text"] for x in isolation_summary(w, "", ["a.example.com"], True))
    assert "open to the entry only" in kept and "open to the entry only" not in beside


def test_a_rule_added_meanwhile_is_not_hit_in_place_of_ours() -> None:
    pve = Pve([rule("80")])
    pve.inserted = dict(FOREIGN)
    asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
    assert pve.rules[0] == FOREIGN
    assert pve.rules[1]["source"] == "192.0.2.2" and pve.rules[1]["comment"] == ENTRY


def test_a_rule_a_person_narrowed_stays_theirs_both_ways() -> None:
    mine = rule("80", source="192.0.2.9")
    pve = Pve([mine])
    said = asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
    assert said and not pve.puts and pve.rules[0]["source"] == "192.0.2.9"
    assert not asyncio.run(entry_ports.set_rules(pve, "n", 7, set(), []))
    assert not pve.puts and pve.rules[0]["source"] == "192.0.2.9"


def test_a_rule_edited_to_several_ports_is_left_and_named() -> None:
    for dport in ("80,443", "80:90"):
        pve = Pve([rule(dport)])
        said = asyncio.run(entry_ports.set_rules(pve, "n", 7, {("tcp", 80)}, ["192.0.2.2"]))
        assert said and dport in str(said[0]) and not pve.puts


def test_a_port_does_not_open_while_an_entry_may_still_serve_it():
    rule = {"comment": entry_ports.ENTRY, "type": "in", "proto": "tcp", "dport": "8080",
            "source": "10.0.0.1"}  # fmt: skip
    assert entry_ports._wanted_rule(rule, set(), [], hold=True) is None
    assert entry_ports._wanted_rule(rule, set(), [])["comment"] == entry_ports.OPEN
