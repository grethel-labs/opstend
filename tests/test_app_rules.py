"""ufw closes what containers need; OpsTend opens what a person approved (#944)."""

import contextlib
import json
import shlex
import subprocess

import pytest
from pydantic import ValidationError

from opstend.workloads import app_rules, host_forward, isolation
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Opens
from opstend.workloads.plan import podman_plan, removal_plan


def network(name, app, subnet, *, internal=False, labels=None):
    third = subnet.split(".")[2]
    return {
        "name": name,
        "internal": internal,
        "labels": {"opstend.workload": app, **(labels or {})},
        "subnets": [{"subnet": subnet, "gateway": f"10.89.{third}.1"}],
    }


class Host:
    """Podman's networks and ufw's list of added rules, spoken as the two programs do."""

    def __init__(self, networks, hand=()):
        self.networks = list(networks)
        self.rules = list(hand)  # lines of `ufw show added`
        self.changed = []

    def __call__(self, argv, data=None):
        if argv[0] == "podman":
            return json.dumps(self.networks)
        if argv[1:3] == ["show", "added"]:
            return "Added user rules (see 'ufw status' for running firewall):\n" + "\n".join(
                self.rules
            )
        self.changed.append(argv[1:])
        words = argv[1:]
        route = words[0] == "route"
        words = words[1:] if route else words
        head = "ufw route " if route else "ufw "
        comment = ""
        if "comment" in words:
            comment = f" comment '{words[words.index('comment') + 1]}'"
            words = words[: words.index("comment")]
        deleting = words[0] == "delete"
        words = words[1:] if deleting else words
        line = head + " ".join(words).replace("from any ", "").removesuffix(" to any")
        if deleting:
            self.rules = [r for r in self.rules if r.split(" comment ")[0] != line]
        else:
            self.rules = [r for r in self.rules if r.split(" comment ")[0] != line]
            self.rules.append(line + comment)
        return ""

    def said(self):
        return [shlex.join(shlex.split(r)[1:-2]) for r in self.rules if "opstend-app" in r]


WEB = network("opstend-wl-web", "web", "10.89.1.0/24", internal=True)
WEB_IN = network("opstend-wl-web-in", "web", "10.89.2.0/24")
NET = network("opstend-wl-net", "net", "10.89.3.0/24")


def test_names_the_released_ports_and_the_way_out_and_nothing_else(tmp_path):
    host = Host([WEB, WEB_IN, NET])
    store = tmp_path / "rules.json"
    app_rules.allow("web", ["8080/tcp"], out=False, run=host, store=store)
    assert sorted(host.said()) == [
        "allow from 10.89.1.0/24 to 10.89.1.1 port 53 proto tcp",
        "allow from 10.89.1.0/24 to 10.89.1.1 port 53 proto udp",
        "allow from 10.89.2.0/24 to 10.89.2.1 port 53 proto tcp",
        "allow from 10.89.2.0/24 to 10.89.2.1 port 53 proto udp",
        "route allow to 10.89.2.0/24 port 8080 proto tcp",
    ], "no way out, and the port only into the network its forwarder is on"
    app_rules.allow("net", ["53/udp"], out=True, run=host, store=store)
    assert "route allow to 10.89.3.0/24 port 53 proto udp" in host.said()
    assert "route allow from 10.89.3.0/24" in host.said()
    assert not any("10.89.2.0/24" in r and "route allow from" in r for r in host.said())
    before = list(host.changed)
    app_rules.sync(run=host, store=store)
    assert host.changed == before, "a second look changes nothing"


def test_the_way_out_of_a_proxy_and_to_the_directory_but_not_of_the_forwarder(tmp_path):
    nets = [
        network("opstend-wl-a", "a", "10.89.1.0/24", internal=True),
        network("opstend-wl-a-out", "a", "10.89.2.0/24"),
        network("opstend-wl-a-dir", "a", "10.89.3.0/24", labels={"opstend.ways": "yes"}),
        network("opstend-wl-a-pub", "a", "10.89.4.0/24"),
    ]
    host = Host(nets)
    app_rules.allow("a", [], out=True, run=host, store=tmp_path / "r.json")
    assert sorted(r for r in host.said() if r.startswith("route")) == [
        "route allow from 10.89.2.0/24",
        "route allow from 10.89.3.0/24",
    ]


def test_rules_follow_the_subnet_when_two_applications_swap_them(tmp_path):
    a = network("opstend-wl-a", "a", "10.89.1.0/24")
    b = network("opstend-wl-b", "b", "10.89.2.0/24")
    host = Host([a, b])
    store = tmp_path / "r.json"
    app_rules.allow("a", ["8080/tcp"], out=True, run=host, store=store)
    app_rules.allow("b", ["9090/tcp"], out=False, run=host, store=store)
    host.networks = [
        network("opstend-wl-a", "a", "10.89.2.0/24"),
        network("opstend-wl-b", "b", "10.89.1.0/24"),
    ]
    app_rules.sync(run=host, store=store)
    routes = sorted(r for r in host.said() if r.startswith("route"))
    assert routes == [
        "route allow from 10.89.2.0/24",
        "route allow to 10.89.1.0/24 port 9090 proto tcp",
        "route allow to 10.89.2.0/24 port 8080 proto tcp",
    ]
    owners = {r.split("'")[1] for r in host.rules if "port 8080" in r or "from 10.89.2" in r}
    assert owners == {"opstend-app a"}


def test_without_networks_or_approval_the_rules_go_and_a_persons_rules_stay(tmp_path):
    hand = [
        "ufw allow 22/tcp",
        "ufw route allow to 10.89.1.0/24 port 8080 proto tcp",
        "ufw route deny to 10.89.1.0/24 port 9090 proto tcp comment 'mine'",
    ]
    host = Host([network("opstend-wl-a", "a", "10.89.1.0/24")], hand)
    store = tmp_path / "r.json"
    app_rules.allow("a", ["8080/tcp", "9090/tcp", "7000/tcp"], out=False, run=host, store=store)
    assert [r for r in host.said() if r.startswith("route")] == [
        "route allow to 10.89.1.0/24 port 7000 proto tcp"
    ], "what a person already decided is left as it is"
    host.networks = []
    app_rules.sync(run=host, store=store)
    assert host.rules == hand, "removed with the network"
    host.networks = [network("opstend-wl-a", "a", "10.89.5.0/24")]
    app_rules.sync(run=host, store=store)
    assert host.said(), "the approval is for the application, not the subnet"
    app_rules.revoke("a", run=host, store=store)
    assert host.rules == hand
    host.networks.append(network("opstend-wl-new", "new", "10.89.6.0/24"))
    app_rules.sync(run=host, store=store)
    assert host.rules == hand, "nothing opens for what nobody approved"


def test_every_rebuild_of_the_workload_firewall_brings_the_rules_along(monkeypatch, tmp_path):
    loaded = []
    monkeypatch.setattr(isolation.shutil, "which", lambda name: f"/usr/sbin/{name}")
    monkeypatch.setattr(isolation, "current_networks", lambda: [])
    monkeypatch.setattr(isolation.hostside, "stored", isolation.hostside.HostRules)
    monkeypatch.setattr(isolation.hostside, "stored_uses", isolation.hostside.HostRules)
    monkeypatch.setattr(isolation.subprocess, "run", lambda *a, **k: loaded.append("table"))
    monkeypatch.setattr(app_rules, "sync", lambda: loaded.append("rules"))
    isolation.apply_locked()
    assert loaded == ["table", "rules"]

    def broken():
        raise RuntimeError("ufw is in the middle of an upgrade")

    monkeypatch.setattr(app_rules, "sync", broken)
    assert "isolated" in isolation.apply_locked(), "the workload firewall stands all the same"


def test_the_root_command_takes_an_application_and_its_ports_and_no_address(monkeypatch):
    asked = []
    monkeypatch.setattr(isolation, "locked", contextlib.nullcontext)
    monkeypatch.setattr(app_rules, "allow", lambda app, ports, out: asked.append((app, ports, out)))
    monkeypatch.setattr(app_rules, "revoke", lambda app: asked.append((app,)))
    request = host_forward.Request
    host_forward.handle(request(action="allow", workload="web", release=["80/tcp"], out=True))
    host_forward.handle(request(action="revoke", workload="web"))
    assert asked == [("web", ["80/tcp"], True), ("web",)]
    for bad in ("80", "80/sctp", "80/tcp; reboot", "10.0.0.0/8"):
        with pytest.raises(ValidationError):
            request(action="allow", workload="web", release=[bad])


def test_a_deployment_opens_only_what_the_application_was_approved_for():
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})

    def asked(plan):
        return [
            json.loads(c.stdin_text) for c in plan if c.argv[-1] == "guest-forward" and c.stdin_text
        ]

    assert not asked(podman_plan(w, "10.0.0.2", []))
    assert not asked(removal_plan(w))
    w.opens = Opens(ports=["3001/tcp"], out=True)
    plan = podman_plan(w, "10.0.0.2", [])
    assert asked(plan) == [
        {"action": "allow", "workload": "kuma", "release": ["3001/tcp"], "out": True}
    ]
    order = [c.argv[-1] for c in plan]
    assert order.index("isolate") < order.index("guest-forward")
    assert order.index("guest-forward") < min(
        i for i, c in enumerate(plan) if c.argv[:2] in (["podman", "run"], ["podman", "create"])
    )
    assert asked(removal_plan(w)) == [{"action": "revoke", "workload": "kuma"}]


def test_a_persons_refusal_stays_and_is_named(tmp_path):
    hand = [
        "ufw route deny to 10.89.1.0/24 port 8080 proto tcp comment 'mine'",
        "ufw route deny port 9090",
        "ufw route allow to 10.89.1.0/24 port 7000 proto tcp",
    ]
    host = Host([network("opstend-wl-a", "a", "10.89.1.0/24")], hand)
    store = tmp_path / "r.json"
    shut = app_rules.allow(
        "a", ["8080/tcp", "9090/tcp", "7000/tcp"], out=False, run=host, store=store
    )
    assert shut == ["8080/tcp", "9090/tcp"]
    assert app_rules.kept_closed("a", run=host, store=store) == shut
    assert app_rules.kept_closed("nobody", run=host, store=store) == []
    assert host.rules[:3] == hand


def test_a_firewall_that_refuses_is_an_error_and_keeps_no_note(tmp_path):
    host = Host([network("opstend-wl-a", "a", "10.89.1.0/24")])
    store = tmp_path / "r.json"

    def refusing(argv, data=None):
        if argv[0] == "ufw" and argv[1] != "show":
            raise subprocess.CalledProcessError(1, argv, "", "ERROR: problem running")
        return host(argv, data)

    with pytest.raises(subprocess.CalledProcessError):
        app_rules.allow("a", ["8080/tcp"], out=False, run=refusing, store=store)
    assert app_rules.notes(store) == {}


def test_a_refusal_as_ufw_lists_a_bare_port_is_seen_too(tmp_path):
    """Seen live: `deny from any to any port 8080 proto tcp` is listed as `8080/tcp`."""
    hand = ["ufw route deny 8080/tcp", "ufw route deny 9090", "ufw route deny 7000/udp"]
    host = Host([network("opstend-wl-a", "a", "10.89.1.0/24")], hand)
    shut = app_rules.allow(
        "a", ["8080/tcp", "9090/tcp", "7000/tcp"], out=False, run=host, store=tmp_path / "r"
    )
    assert shut == ["8080/tcp", "9090/tcp"]
    host.rules.append("ufw deny 53")
    assert "names" in app_rules.kept_closed("a", run=host, store=tmp_path / "r")
