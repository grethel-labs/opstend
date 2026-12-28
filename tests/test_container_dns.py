"""The rule at a Proxmox node that lets the containers of OpsTend resolve names."""

from __future__ import annotations

import json
import threading

import pytest

from opstend.workloads import container_dns as dns


class Pve:
    """`pvesh` over the rules of one node, as Proxmox keeps them: positions and a digest."""

    def __init__(self, *rules):
        self.rules = [dict(r) for r in rules]
        self.writes = []
        self.version = 0

    def __call__(self, argv):
        verb, path = argv[1], argv[2]
        options = {
            argv[i][2:]: argv[i + 1] for i in range(3, len(argv), 2) if argv[i] != "--output-format"
        }
        if verb == "get":
            return json.dumps(
                [{**r, "pos": i, "digest": f"d{self.version}"} for i, r in enumerate(self.rules)]
            )
        assert options.pop("digest", f"d{self.version}") == f"d{self.version}", "stale"
        self.writes.append((verb, path, options))
        self.version += 1
        if verb == "create":
            self.rules.insert(0, {**options, "enable": int(options["enable"])})
        elif verb == "set":
            self.rules[int(path.rsplit("/", 1)[1])].update(options)
        else:
            del self.rules[int(path.rsplit("/", 1)[1])]
        return ""

    def sources(self):
        return [r["source"] for r in self.rules if r.get("comment") == dns.COMMENT]


HAND = {"type": "in", "action": "ACCEPT", "proto": "udp", "dport": "53", "comment": "mine",
        "source": "10.0.0.0/8", "enable": 1}  # fmt: skip


def test_the_networks_of_opstend_get_one_rule_and_nothing_else_changes(tmp_path):
    pve, state = Pve(HAND), tmp_path / "state.json"
    said = dns.sync(["10.89.1.0/24", "10.89.3.0/24"], "pve1", pve, state)
    assert pve.sources() == ["10.89.1.0/24,10.89.3.0/24"]
    assert HAND.items() <= pve.rules[1].items()
    rule = pve.rules[0]
    assert (rule["type"], rule["action"], rule["macro"], rule["enable"]) == (
        "in",
        "ACCEPT",
        "DNS",
        1,
    )
    assert pve.writes[0][1] == "/nodes/pve1/firewall/rules"
    assert said and "10.89.1.0/24" in said[0]
    pve.writes.clear()
    assert dns.sync(["10.89.3.0/24", "10.89.1.0/24"], "pve1", pve, state) == []
    assert pve.writes == [], "written only when something changes"


def test_a_network_that_went_leaves_the_rule_and_the_last_one_takes_it(tmp_path):
    pve, state = Pve(HAND), tmp_path / "state.json"
    dns.sync(["10.89.1.0/24", "10.89.3.0/24"], "pve1", pve, state)
    dns.sync(["10.89.3.0/24"], "pve1", pve, state)
    assert pve.sources() == ["10.89.3.0/24"]
    dns.sync([], "pve1", pve, state)
    assert pve.sources() == [] and len(pve.rules) == 1


def test_many_networks_are_split_and_the_families_kept_apart(tmp_path):
    pve = Pve()
    v4 = [f"10.89.{n}.0/24" for n in range(0, 120, 2)]  # not adjacent: none merge
    dns.sync([*v4, "fd00:1::/64"], "pve1", pve, tmp_path / "state.json")
    found = pve.sources()
    assert len(found) > 2 and all(len(s) <= dns.MAX_SOURCE for s in found)
    assert sorted(x for s in found for x in s.split(",")) == sorted([*v4, "fd00:1::/64"])
    assert all(":" not in s or "." not in s for s in found)


@pytest.mark.parametrize("edit", [{"source": "10.89.9.0/24"}, {"enable": 0}])
def test_a_rule_somebody_changed_is_left_alone_and_said(tmp_path, edit):
    pve, state = Pve(), tmp_path / "state.json"
    dns.sync(["10.89.1.0/24"], "pve1", pve, state)
    pve.rules[0].update(edit)
    pve.writes.clear()
    with pytest.raises(dns.Changed, match="changed by hand"):
        dns.sync(["10.89.1.0/24", "10.89.3.0/24"], "pve1", pve, state)
    assert pve.writes == []


def test_a_host_that_cannot_be_asked_says_why_and_changes_are_reported_once(tmp_path, monkeypatch):
    monkeypatch.setattr(dns, "PVE", tmp_path)
    monkeypatch.setattr(dns, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(dns, "PENDING", tmp_path / "changes")
    monkeypatch.setattr(dns.shutil, "which", lambda _name: "/usr/bin/pvesh")
    monkeypatch.setattr(dns, "networks", lambda: ["10.89.1.0/24"])

    def not_yet(*_a):
        raise OSError("cluster file system not ready")

    monkeypatch.setattr(dns, "sync", not_yet)
    assert dns.keep_up() == "cluster file system not ready"
    monkeypatch.setattr(dns, "sync", lambda *_a: ["Names resolve for 10.89.1.0/24"])
    assert dns.keep_up() == ""
    assert dns.report() == ["Names resolve for 10.89.1.0/24"]
    assert dns.report() == []


def test_the_changes_are_taken_only_while_nobody_writes_them(tmp_path, monkeypatch):
    monkeypatch.setattr(dns, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(dns, "PENDING", tmp_path / "changes")
    dns.PENDING.write_text("first\n")
    found = []
    reader = threading.Thread(target=lambda: found.extend(dns.report()))
    with dns._locked():
        reader.start()
        reader.join(0.2)
        assert reader.is_alive(), "waits for the writer"
        with dns.PENDING.open("a") as log:
            log.write("second\n")
    reader.join(5)
    assert found == ["first", "second"] and not dns.PENDING.exists()


@pytest.mark.parametrize(
    "cluster,node,on",
    [
        ("[OPTIONS]\nenable: 1\n", "", True),
        ("[OPTIONS]\nenable: 1\n", "[OPTIONS]\nenable: 0\n", False),
        ("[OPTIONS]\nenable: 0\n", "", False),
        ("", "", False),
    ],
)
def test_the_firewall_is_named_as_a_cause_only_where_it_is_on(
    tmp_path, monkeypatch, cluster, node, on
):
    monkeypatch.setattr(dns, "PVE", tmp_path / "local")
    (tmp_path / "firewall").mkdir()
    dns.PVE.mkdir()
    (tmp_path / "firewall" / "cluster.fw").write_text(cluster)
    (dns.PVE / "host.fw").write_text(node)
    assert dns.said("no quorum").startswith(dns.BLOCKED if on else dns.FAILED)


def test_a_look_at_what_stands_in_the_way_leaves_the_changes_for_the_audit_log(
    tmp_path, monkeypatch, capsys
):
    from opstend import cli

    monkeypatch.setattr(dns, "LOCK", tmp_path / "lock")
    monkeypatch.setattr(dns, "PENDING", tmp_path / "changes")
    monkeypatch.setattr(dns, "keep_up", lambda: "no quorum")
    dns.PENDING.write_text("Names resolve for 10.89.1.0/24\n")
    assert cli.main(["container-dns-check"]) == 0
    assert "Names resolve" not in capsys.readouterr().out and dns.PENDING.exists()
    assert cli.main(["container-dns"]) == 0
    assert "Names resolve" in capsys.readouterr().out and not dns.PENDING.exists()
    assert dns.report() == [], "a second reader finds nothing, and does not fail"
