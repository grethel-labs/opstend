"""The root command that passes a port of a server on to its virtual machine on libvirt
(#926): what it starts, what it opens in the host's firewall, and what it refuses."""

from __future__ import annotations

import json
import multiprocessing
import subprocess
import time

import pytest
from pydantic import ValidationError

from opstend.workloads import host_forward as hf

ADD = "opstend-mqtt-in-1883-config"


class Crash(Exception):
    """The command dies here."""


class Machine:
    """A host with libvirt's `default` network on virbr0, and at most one firewall."""

    def __init__(self, firewall="", rules=(), nft=(), listening=()):
        self.firewall, self.nft = firewall, list(nft)
        self.listening, self.containers = list(listening), set()
        self.labels: dict[str, str] = {}  # container -> the configuration it was started with
        self.rules = dict(rules) if firewall == "ufw" else set(rules)
        self.ran: list[list[str]] = []
        self.stdin: dict[str, str] = {}

    def __call__(self, argv, stdin=None):
        self.ran.append(argv)
        line = " ".join(argv)
        if stdin is not None:
            self.stdin[line] = stdin
        out, code = "", 0
        if line == "virsh net-list --name":
            out = "default\n"
        elif argv[0] == "ss":
            out = "".join(f"LISTEN 0 128 0.0.0.0:{p} 0.0.0.0:*\n" for p in self.listening)
        elif argv[:2] == ["podman", "run"]:
            name = argv[argv.index("--name") + 1]
            self.containers.add(name)
            self.labels[name] = " ".join(a for a in argv if a.startswith("opstend.config="))
        elif argv[:2] == ["podman", "inspect"]:
            if argv[-1] not in self.containers:
                code = 125
            out = f"true {self.labels.get(argv[-1], '').partition('=')[2]}\n"
        elif argv[:3] == ["podman", "rm", "-f"]:
            self.containers.discard(argv[-1])
        elif argv[:3] == ["podman", "container", "exists"]:
            code = 0 if argv[3] in self.containers else 1
        elif line == "virsh net-info default":
            out = "Name: default\nBridge: virbr0\n"
        elif argv[:4] == ["ip", "-j", "route", "get"]:
            dev = "virbr0" if argv[4].startswith("192.168.122.") else "eth0"
            out = json.dumps([{"dst": argv[4], "dev": dev}])
        elif argv[:3] == ["ip", "-j", "addr"]:
            out = json.dumps([{"ifname": "eth0", "addr_info": [{"local": "10.0.0.1"}]}])
        elif line == "firewall-cmd --state":
            code = 0 if self.firewall == "firewalld" else 1
        elif line == "ufw status":
            out = "Status: active\n" if self.firewall == "ufw" else "Status: inactive\n"
        elif argv[0] == "firewall-cmd":
            code, out = self._firewalld(argv)
        elif argv[0] == "ufw":
            out = self._ufw(argv)
        elif argv[0] == "nft":
            out = json.dumps({"nftables": self.nft})
        if code:
            raise subprocess.CalledProcessError(code, argv, out, "")
        return out

    def _firewalld(self, argv):
        if "--get-zone-of-interface=eth0" in argv:
            return 0, "public\n"
        kept = "permanent" if "--permanent" in argv else "runtime"
        for arg in argv:
            verb, _, what = arg.partition("=")
            if verb in ("--query-port", "--query-rich-rule"):
                return (0 if (kept, what) in self.rules else 1), ""
            if verb in ("--add-port", "--add-rich-rule"):
                self.rules.add((kept, what))
            if verb in ("--remove-port", "--remove-rich-rule"):
                self.rules.discard((kept, what))
        return 0, ""

    def _ufw(self, argv):
        """As ufw 0.36 does it: a rule is known by where it leads, its action and comment
        are replaced by adding it again, and `show added` writes them in its own words."""
        if argv[1:] == ["show", "added"]:
            said = ["Added user rules (see 'ufw status' for running firewall):"]
            for (to, port), (action, comment) in self.rules.items():
                to, _, sender = to.partition("<")
                where = f"{port}/tcp" if to == "any" else f"to {to} port {port} proto tcp"
                if sender:
                    where = f"from {sender} to {to} port {port} proto tcp"
                note = f" comment '{comment}'" if comment else ""
                said.append(f"ufw {action} {where}{note}")
            return "\n".join(said) + "\n"
        rest = list(argv[1:])
        delete = rest[0] == "delete"
        rest = rest[1:] if delete else rest
        action, spec = rest[0], rest[1:]
        comment = spec[spec.index("comment") + 1] if "comment" in spec else ""
        to, port = spec[spec.index("to") + 1], int(spec[spec.index("port") + 1])
        if "from" in spec and spec[spec.index("from") + 1] != "any":
            to += "<" + spec[spec.index("from") + 1]
        if delete:
            if isinstance(self.rules, set):  # the machine switched to firewalld meanwhile
                return "Rule deleted\n"
            if self.rules.get((to, port), ("",))[0] == action:
                del self.rules[(to, port)]
            return "Rule deleted\n"
        self.rules[(to, port)] = (action, comment)
        return "Rule added\n"

    def lines(self, start):
        return [" ".join(a) for a in self.ran if " ".join(a).startswith(start)]


def request(action="open", **given):
    found = {
        "action": action, "workload": "mqtt", "port": 1883, "listen": "10.0.0.1",
        "listen_port": 1883, "target": "192.168.122.50", "target_port": 1883,
    }  # fmt: skip
    return hf.Request.model_validate({**found, **given})


@pytest.fixture
def store(tmp_path):
    return tmp_path / "guest-forwards.json"


def started(machine):
    return next(a for a in machine.ran if a[:2] == ["podman", "run"])


def test_it_listens_in_the_hosts_network_on_that_one_address_only(store):
    machine = Machine()
    hf.handle(request(), machine, store)
    run = started(machine)
    assert run[run.index("--network") + 1] == "host"
    assert "--publish" not in run
    (config,) = machine.stdin.values()
    assert "bind 10.0.0.1:1883" in config
    assert "0.0.0.0" not in config and "bind :" not in config
    assert "server app 192.168.122.50:1883 check" in config


@pytest.mark.parametrize(("port", "own_ids"), [(1883, True), (80, False)])
def test_a_low_port_gets_only_the_right_to_bind_it(store, port, own_ids):
    machine = Machine()
    hf.handle(request(listen_port=port), machine, store)
    run = started(machine)
    assert ("--userns=auto" in run) is own_ids
    assert ("--cap-add=NET_BIND_SERVICE" in run) is not own_ids
    assert "--cap-drop=ALL" in run and "--security-opt=no-new-privileges" in run


@pytest.mark.parametrize("target", ["127.0.0.1", "10.0.0.9", "8.8.8.8", "169.254.1.1"])
def test_only_a_machine_on_a_libvirt_network_is_passed_on_to(store, target):
    machine = Machine()
    with pytest.raises((RuntimeError, ValidationError)):
        hf.handle(request(target=target), machine, store)
    assert not machine.lines("podman")


def test_without_a_firewall_nothing_is_opened(store):
    assert hf.handle(request(), Machine(), store) == {"firewall": "", "opened": False}


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_what_it_opened_is_closed_again(store, firewall):
    machine = Machine(firewall)
    assert hf.handle(request(), machine, store) == {"firewall": firewall, "opened": True}
    assert machine.rules
    assert all("10.0.0.1" in str(rule) for rule in machine.rules)
    hf.handle(request("close"), machine, store)
    assert not machine.rules
    assert json.loads(store.read_text()) == {}


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_a_rule_the_person_already_had_stays(store, firewall):
    first = Machine(firewall)
    hf.handle(request(), first, store)
    theirs = first.rules.copy()
    store.unlink()
    machine = Machine(firewall, rules=theirs)
    assert hf.handle(request(), machine, store)["opened"] is False
    hf.handle(request("close"), machine, store)
    assert machine.rules == theirs


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_opening_again_keeps_it_ours(store, firewall):
    machine = Machine(firewall)
    hf.handle(request(), machine, store)
    hf.handle(request(), machine, store)
    hf.handle(request("close"), machine, store)
    assert not machine.rules


def test_a_rule_is_noted_before_it_is_added_so_a_crash_leaves_nothing_open(store):
    class Dies(Machine):
        def __call__(self, argv, stdin=None):
            out = super().__call__(argv, stdin)
            if argv[:2] == ["ufw", "allow"]:
                raise Crash
            return out

    machine = Dies("ufw")
    with pytest.raises(Crash):
        hf.handle(request(), machine, store)
    hf.handle(request("close"), machine, store)
    assert not machine.rules


def test_a_port_that_changed_closes_the_old_one(store):
    machine = Machine("ufw")
    hf.handle(request(), machine, store)
    hf.handle(request(listen_port=11883), machine, store)
    assert len(machine.rules) == 1
    assert "11883" in str(machine.rules)


def chain(policy="drop", table="filter"):
    return {"chain": {"family": "inet", "table": table, "name": "input", "hook": "input",
                      "policy": policy}}  # fmt: skip


def accepts(port, table="filter"):
    match = {"match": {"op": "==", "left": {"payload": {"protocol": "tcp", "field": "dport"}},
                       "right": port}}  # fmt: skip
    return {"rule": {"family": "inet", "table": table, "chain": "input",
                     "expr": [match, {"accept": None}]}}  # fmt: skip


@pytest.mark.parametrize(
    ("nft", "blocked"),
    [
        ([chain()], [1883, 8883]),
        ([chain(), accepts(1883)], [8883]),
        ([chain(), accepts({"set": [1883, 8883]})], []),
        ([chain("accept")], []),
        ([], []),
    ],
)
def test_own_nftables_rules_that_drop_what_arrives_are_named(store, nft, blocked):
    found = hf.handle(request("look", ports=[1883, 8883]), Machine(nft=nft), store)
    assert found == {"firewall": "nftables" if blocked else "", "blocked": blocked}


def test_a_firewall_opstend_can_open_blocks_nothing(store):
    found = hf.handle(request("look", ports=[1883]), Machine("ufw", nft=[chain()]), store)
    assert found == {"firewall": "ufw", "blocked": []}


@pytest.mark.parametrize("theirs", [("allow", ""), ("allow", "my broker"), ("limit", "")], ids=str)
def test_a_ufw_rule_of_the_person_keeps_its_comment_and_stays(store, theirs):
    machine = Machine("ufw")
    machine.rules[("10.0.0.1", 1883)] = theirs
    assert hf.handle(request(), machine, store)["opened"] is False
    hf.handle(request("close"), machine, store)
    assert machine.rules == {("10.0.0.1", 1883): theirs}


def test_what_it_adds_to_ufw_says_where_it_comes_from(store):
    machine = Machine("ufw")
    hf.handle(request(), machine, store)
    assert machine.rules == {("10.0.0.1", 1883): ("allow", "opstend mqtt")}
    hf.handle(request("close"), machine, store)
    assert machine.rules == {}


@pytest.mark.parametrize("action", ["deny", "reject"])
def test_a_port_the_person_closed_in_ufw_stays_closed_and_is_said(store, action):
    machine = Machine("ufw")
    machine.rules[("10.0.0.1", 1883)] = (action, "no")
    assert hf.handle(request("look", ports=[1883, 8883]), machine, store)["blocked"] == [1883]
    assert hf.handle(request(), machine, store)["opened"] is False
    assert machine.rules == {("10.0.0.1", 1883): (action, "no")}


class Failing(Machine):
    """Some commands fail: `failing(line)` gives the exception, or None."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failing = lambda line: None

    def __call__(self, argv, stdin=None):
        if (error := self.failing(" ".join(argv))) is not None:
            self.ran.append(argv)
            raise error
        return super().__call__(argv, stdin)


def failed(code=1):
    return subprocess.CalledProcessError(code, ["x"], "", "")


def test_the_running_forwarder_stays_while_the_image_cannot_be_fetched(store):
    machine = Failing()
    offline = ("podman image exists", "podman pull")
    machine.failing = lambda line: failed() if line.startswith(offline) else None
    with pytest.raises(subprocess.CalledProcessError):
        hf.handle(request(), machine, store)
    assert not machine.lines("podman rm") and not machine.lines("podman secret")


def test_an_image_that_is_there_is_not_fetched_again(store):
    machine = Machine()
    hf.handle(request(), machine, store)
    assert machine.lines("podman image exists") and not machine.lines("podman pull")


def test_a_stopped_firewalld_loses_the_lasting_rule_all_the_same(store):
    machine = Failing("firewalld")
    hf.handle(request(), machine, store)
    machine.failing = lambda line: failed(252) if line.startswith("firewall-cmd") else None
    hf.handle(request("close"), machine, store)
    (offline,) = machine.lines("firewall-offline-cmd")
    assert "--remove-rich-rule=" in offline and "--zone=public" in offline
    assert hf._read(store) == {}


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_a_rule_that_cannot_be_removed_stays_noted_and_is_said(store, firewall):
    machine = Failing(firewall)
    hf.handle(request(), machine, store)
    stuck = ("firewall-cmd", "firewall-offline-cmd", "ufw delete")
    machine.failing = lambda line: failed() if line.startswith(stuck) else None
    with pytest.raises(RuntimeError, match=firewall):
        hf.handle(request("close"), machine, store)
    assert "mqtt/1883" in hf._read(store)


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_a_firewall_that_was_uninstalled_does_not_hold_up_a_removal(store, firewall):
    machine = Failing(firewall)
    hf.handle(request(), machine, store)
    gone = ("firewall-", "ufw")
    machine.failing = lambda line: FileNotFoundError() if line.startswith(gone) else None
    hf.handle(request("close"), machine, store)
    assert hf._read(store) == {}


def test_a_change_of_firewall_takes_the_old_rule_along(store):
    machine = Machine("ufw")
    hf.handle(request(), machine, store)
    machine.firewall, machine.rules = "firewalld", set()
    hf.handle(request(), machine, store)
    assert machine.lines("ufw delete")
    assert hf._read(store)["mqtt/1883"]["firewall"] == "firewalld"


def general(**left):
    """A rule that accepts without naming a port, such as `ip saddr 192.168.1.0/24 accept`."""
    match = {"match": {"op": "==", "left": left, "right": "x"}}
    return {"rule": {"family": "inet", "table": "filter", "chain": "input",
                     "expr": [match, {"accept": None}]}}  # fmt: skip


@pytest.mark.parametrize(
    "rule",
    [general(payload={"protocol": "ip", "field": "saddr"}), general(meta={"key": "iifname"})],
    ids=["by sender", "by interface"],
)
def test_a_rule_that_accepts_without_a_port_leaves_it_open_to_doubt(store, rule):
    found = hf.handle(request("look", ports=[1883]), Machine(nft=[chain(), rule]), store)
    assert found == {"firewall": "nftables", "blocked": [], "unsure": [1883]}


@pytest.mark.parametrize(
    "rule",
    [
        {"rule": {"family": "inet", "table": "filter", "chain": "input", "expr": [
            {"match": {"op": "==", "left": {"meta": {"key": "iifname"}}, "right": "lo"}},
            {"accept": None}]}},
        general(ct={"key": "state"}),
        general(payload={"protocol": "icmp", "field": "type"}),
    ],
    ids=["loopback", "answers", "ping"],
)  # fmt: skip
def test_the_usual_rules_do_not_put_a_closed_port_in_doubt(store, rule):
    found = hf.handle(request("look", ports=[1883]), Machine(nft=[chain(), rule]), store)
    assert found == {"firewall": "nftables", "blocked": [1883]}


# --- the cluster port of a node in a virtual machine (#926) ----------------------------


def node_request(action="node-open", **given):
    found = {
        "action": action, "workload": "opr-mqtt", "listen": "10.0.0.1", "target": "192.168.122.50",
        "sources": ["10.0.0.1", "10.0.0.2", "fd00::2"],
    }  # fmt: skip
    return hf.Request.model_validate({**found, **given})


def test_a_nodes_cluster_port_lets_only_the_fleets_addresses_through(store):
    machine = Machine()
    found = hf.handle(node_request(), machine, store)
    assert found["port"] == 47500
    (config,) = machine.stdin.values()
    assert "bind 10.0.0.1:47500" in config
    assert "acl fleet src 10.0.0.1 10.0.0.2 fd00::2" in config
    assert "tcp-request connection reject unless fleet" in config
    assert "server app 192.168.122.50:47471 check" in config


def test_a_cluster_port_something_listens_on_or_an_application_holds_is_left_alone(store):
    machine = Machine(listening=[47500])
    assert hf.handle(node_request(taken=[47501]), machine, store)["port"] == 47502


def test_a_cluster_port_stays_the_same_when_it_is_opened_again(store):
    machine = Machine(listening=[47507])  # its own forwarder, listening
    machine.containers = {"opstend-node-opr-mqtt"}
    assert hf.handle(node_request(listen_port=47507), machine, store)["port"] == 47507


def test_a_port_outside_the_range_is_not_taken_over(store):
    assert hf.handle(node_request(listen_port=8443), Machine(), store)["port"] == 47500


@pytest.mark.parametrize("sources", [[], ["everyone"], ["0.0.0.0/0"]])
def test_a_cluster_port_needs_addresses_and_only_addresses(store, sources):
    machine = Machine()
    with pytest.raises((ValueError, ValidationError)):
        hf.handle(node_request(sources=sources), machine, store)
    assert not machine.lines("podman run")


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_the_firewall_opens_for_a_node_only_when_allowed_to(store, firewall):
    machine = Machine(firewall)
    found = hf.handle(node_request(open_port=False), machine, store)
    assert found == {"port": 47500, "firewall": firewall, "opened": False}
    assert not machine.rules
    assert hf.handle(node_request(listen_port=47500), machine, store)["opened"] is True
    hf.handle(node_request("node-close"), machine, store)
    assert not machine.rules
    assert machine.lines("podman rm")[-1].endswith("opstend-node-opr-mqtt")


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
def test_the_firewall_lets_only_the_fleets_addresses_reach_a_nodes_port(store, firewall):
    machine = Machine(firewall)
    hf.handle(node_request(), machine, store)
    said = str(machine.rules)
    # IPv6 senders cannot arrive at an IPv4 address: no rule of theirs
    assert "10.0.0.1" in said and "10.0.0.2" in said and "fd00::2" not in said
    hf.handle(node_request(listen_port=47500, sources=["10.0.0.1", "10.0.0.3"]), machine, store)
    said = str(machine.rules)
    assert "10.0.0.3" in said and "10.0.0.2" not in said
    hf.handle(node_request("node-close"), machine, store)
    assert not machine.rules and json.loads(store.read_text()) == {}


def test_a_senders_rule_the_person_had_stays(store):
    theirs = {("10.0.0.1<10.0.0.2", 47500): ("allow", "mine")}
    machine = Machine("ufw", rules=theirs)
    hf.handle(node_request(), machine, store)
    hf.handle(node_request("node-close"), machine, store)
    assert machine.rules == theirs


def test_a_refusal_of_one_sender_does_not_count_as_a_closed_port(store):
    machine = Machine("ufw")
    machine.rules[("any<192.0.2.9", 1883)] = ("deny", "not this one")
    assert hf.handle(request("look", ports=[1883]), machine, store)["blocked"] == []


@pytest.mark.parametrize("where", ["from", "everyone"])
def test_a_node_port_a_rule_of_the_person_refuses_is_said_as_refused(store, where):
    machine = Machine("ufw")
    key = "10.0.0.1<10.0.0.2" if where == "from" else "any"
    machine.rules[(key, 47500)] = ("deny", "no")
    found = hf.handle(node_request(sources=["10.0.0.2"]), machine, store)
    assert found.get("refused") is True


def test_asking_again_restarts_nothing_and_puts_back_what_is_gone(store):
    machine = Machine("ufw")
    hf.handle(node_request(), machine, store)
    before = dict(machine.rules)
    hf.handle(node_request(listen_port=47500), machine, store)
    assert len(machine.lines("podman run")) == 1
    del machine.rules[next(iter(machine.rules))]
    hf.handle(node_request(listen_port=47500), machine, store)
    assert machine.rules == before and len(machine.lines("podman run")) == 1
    machine.containers.clear()
    hf.handle(node_request(listen_port=47500), machine, store)
    assert len(machine.lines("podman run")) == 2
    hf.handle(node_request(listen_port=47500, sources=["10.0.0.1"]), machine, store)
    assert len(machine.lines("podman run")) == 3


def _opens_in_its_own_process(store, workload, sources, port):
    hf.handle(node_request(workload=workload, sources=sources, taken=[port]),
              Machine("ufw"), store)  # fmt: skip


def test_two_processes_at_once_both_keep_their_note(store, monkeypatch):
    read = hf._read

    def slow(path):
        found = read(path)
        time.sleep(0.2)  # the other process comes in between reading and writing
        return found

    monkeypatch.setattr(hf, "_read", slow)
    fork = multiprocessing.get_context("fork")
    both = [
        fork.Process(target=_opens_in_its_own_process, args=(store, f"opr-{n}", [f"10.0.0.{n}"], 0))
        for n in (2, 3)
    ]
    for one in both:
        one.start()
    for one in both:
        one.join(20)
    assert [one.exitcode for one in both] == [0, 0]
    assert sorted(read(store)) == ["node-opr-2/47471/10.0.0.2", "node-opr-3/47471/10.0.0.3"]


def test_a_process_that_keeps_the_note_too_long_is_said(store, monkeypatch):
    monkeypatch.setattr(hf, "LOCK_S", 0.3)
    with hf._locked(store), pytest.raises(RuntimeError, match="try again"), hf._locked(store):
        pass


@pytest.mark.parametrize("firewall", ["firewalld", "ufw"])
@pytest.mark.parametrize("open_port", [True, False])
def test_a_rule_of_the_person_that_lets_the_way_through_counts_as_open(store, firewall, open_port):
    machine = Machine(firewall)
    hf.handle(node_request(sources=["10.0.0.2"]), machine, store)
    theirs = machine.rules.copy()
    store.unlink()  # nothing of ours is noted: these rules are the person's
    found = hf.handle(node_request(sources=["10.0.0.2"], open_port=open_port), machine, store)
    assert found["opened"] is True and machine.rules == theirs
    hf.handle(node_request("node-close"), machine, store)
    assert machine.rules == theirs  # never closed by OpsTend


# --- where a machine is now (#923) ------------------------------------------------------


class Seeing(Machine):
    """A server that has seen machines on its bridge."""

    def __init__(self, neighbours=(), leases=()):
        super().__init__()
        self.neighbours, self.leases = list(neighbours), list(leases)

    def __call__(self, argv, stdin=None):
        line = " ".join(argv)
        if line.startswith("ip -j neigh show dev virbr0"):
            return json.dumps(
                [{"dst": a, "lladdr": m, "state": [s]} for a, m, s in self.neighbours]
            )
        if line == "virsh net-dhcp-leases default":
            return "".join(
                f" 2026-12-27 10:00:00   {m}   ipv4   {a}/24   vm   -\n" for a, m in self.leases
            )
        if line == "ip -j addr show dev virbr0":
            return json.dumps([{"addr_info": [{"family": "inet", "local": "192.168.122.1",
                                               "prefixlen": 24}]}])  # fmt: skip
        if line == "ip -j route show default":
            return json.dumps([{"gateway": "10.0.0.254"}])
        if argv[0] == "cat":
            return "# comment\nnameserver 10.0.0.53\nnameserver fd00::1\n"
        return super().__call__(argv, stdin)


def where(machine, store):
    request = node_request("where", mac="52:54:00:AA:BB:CC")
    return hf.handle(request, machine, store)


def test_the_server_says_where_it_has_seen_the_machines_network_card(store):
    machine = Seeing(
        neighbours=[
            ("192.168.122.50", "52:54:00:aa:bb:cc", "FAILED"),
            ("192.168.122.60", "52:54:00:aa:bb:cc", "REACHABLE"),
            ("192.168.122.70", "52:54:00:00:00:01", "STALE"),
        ],
        leases=[("192.168.122.61", "52:54:00:aa:bb:cc"), ("192.168.122.71", "52:54:00:00:00:02")],
    )
    assert where(machine, store) == {
        "addresses": ["192.168.122.60", "192.168.122.61"],
        "network": "192.168.122.0/24",
        "gateway": "10.0.0.254",
        "dns": ["10.0.0.53", "fd00::1"],
    }


def test_a_server_that_has_not_seen_the_card_says_nothing(store):
    assert where(Seeing(), store)["addresses"] == []
