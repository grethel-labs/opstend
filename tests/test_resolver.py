import io
import json
import os
import stat
import subprocess

import pytest
from pydantic import ValidationError

from opstend import agent, resolver
from opstend.resolver import BEGIN, END, Request


class Podman:
    """Podman's networks on the host, as `podman network ls` and `update` see them."""

    def __init__(self, *networks):
        self.networks = {n["name"]: n for n in networks}
        self.calls: list[list[str]] = []

    def __call__(self, argv, **kw):
        assert argv[0] == "podman", argv
        self.calls.append(argv)
        if argv[1:] == ["network", "ls", "--format", "json"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(list(self.networks.values())))
        assert argv[1:3] == ["network", "update"], argv
        net = self.networks[argv[3]]
        have = net.setdefault("network_dns_servers", [])
        pairs = list(zip(argv[4::2], argv[5::2], strict=True))
        for flag, server in pairs:
            if flag == "--dns-drop":
                have.remove(server)
        have += [server for flag, server in pairs if flag == "--dns-add"]
        if not have:
            del net["network_dns_servers"]
        return subprocess.CompletedProcess(argv, 0, "")

    def updates(self):
        return [c for c in self.calls if c[1:3] == ["network", "update"]]


def network(name, internal=False, dns=True, servers=(), **labels):
    net = {"name": name, "driver": "bridge", "internal": internal, "dns_enabled": dns,
           "labels": {"opstend.workload": "app", **labels} if name.startswith("opstend-")
           else labels}  # fmt: skip
    if servers:
        net["network_dns_servers"] = list(servers)
    return net


@pytest.fixture
def podman(monkeypatch):
    fake = Podman()
    monkeypatch.setattr(resolver.subprocess, "run", fake)
    return fake


@pytest.fixture
def host(tmp_path, monkeypatch, podman):
    """A host without systemd-resolved: names come from /etc/resolv.conf."""
    resolv = tmp_path / "resolv.conf"
    resolv.write_text("# from the installer\nnameserver 1.1.1.1\nsearch example.org\n")
    resolv.chmod(0o644)
    monkeypatch.setattr(resolver, "RESOLV", resolv)
    monkeypatch.setattr(resolver, "DROPIN", tmp_path / "resolved.conf.d" / "opstend-directory.conf")
    conf_d = tmp_path / "containers" / "containers.conf.d"
    monkeypatch.setattr(resolver, "CONTAINERS_DNS", conf_d / "50-opstend-directory-dns.conf")
    monkeypatch.setattr(resolver, "CONTAINERS_STATE", tmp_path / "opstend" / "directory-dns.json")
    containers_conf = tmp_path / "containers.conf"  # as /usr/share/containers has it
    containers_conf.write_text("[containers]\n")
    containers_conf.chmod(0o644)
    monkeypatch.setattr(resolver, "CONTAINERS_CONF", (containers_conf,))
    monkeypatch.setattr(
        resolver.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.96.0.10", 0))]
    )
    return resolv


WANT = Request(zone="ipa.home.arpa", servers=["10.96.0.10"], name="ipa01.ipa.home.arpa")


def test_the_directory_goes_first_and_the_old_servers_stay(host):
    out = resolver.apply(WANT)
    text = host.read_text()
    assert text.splitlines()[:4] == [
        BEGIN,
        "nameserver 10.96.0.10",
        "options timeout:1 attempts:2",
        END,
    ]
    assert "nameserver 1.1.1.1" in text and "search example.org" in text
    assert out == {
        "backend": "resolv.conf",
        "zone": "ipa.home.arpa",
        "resolved": ["10.96.0.10"],
        "containers": {"servers": ["1.1.1.1"], "networks": 0},
    }
    assert host.stat().st_mode & 0o777 == 0o644  # every user still resolves names


def test_applying_twice_writes_one_block_and_off_removes_exactly_it(host):
    before = host.read_text()
    resolver.apply(WANT)
    resolver.apply(WANT)
    assert host.read_text().count(BEGIN) == 1
    resolver.apply(Request())
    assert host.read_text() == before


def test_a_linked_resolv_conf_of_another_program_is_left_alone(tmp_path, monkeypatch, host):
    other = tmp_path / "nm-resolv.conf"
    other.write_text("nameserver 192.168.1.1\n")
    host.unlink()
    host.symlink_to(other)
    with pytest.raises(RuntimeError, match="managed by another program"):
        resolver.apply(WANT)
    assert other.read_text() == "nameserver 192.168.1.1\n"


def test_with_systemd_resolved_a_routing_domain_is_set(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    ran = []
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: ran.append(argv))
    before = host.read_text()
    out = resolver.apply(WANT)
    assert resolver.DROPIN.read_text().splitlines()[-2:] == [
        "DNS=10.96.0.10",
        "Domains=~ipa.home.arpa",
    ]
    assert ran == [["systemctl", "restart", "systemd-resolved"]]
    assert out["backend"] == "resolved"
    assert resolver.DROPIN.stat().st_mode & 0o004  # readable by systemd-resolved's user
    assert host.read_text() == before
    resolver.apply(Request())
    assert not resolver.DROPIN.exists()


def test_an_unknown_name_still_answers(host, monkeypatch):
    def fail(*a, **k):
        raise OSError("no such name")

    monkeypatch.setattr(resolver.socket, "getaddrinfo", fail)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    monkeypatch.setattr(resolver, "_exchange", lambda *a: (_ for _ in ()).throw(TimeoutError()))
    assert resolver.apply(WANT)["resolved"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"zone": "ipa.home.arpa", "servers": ["1.1.1.1"]},
        {"zone": "ipa.home.arpa", "servers": ["127.0.0.1"]},
        {"zone": "ipa.home.arpa\nnameserver 1.1.1.1", "servers": ["10.96.0.10"]},
        {"zone": "ipa.home.arpa", "servers": ["10.96.0.10"], "options": "rotate"},
        {"zone": "x", "servers": ["10.0.0.1", "10.0.0.2", "10.0.0.3", "10.0.0.4"]},
    ],
)
def test_requests_that_could_write_anything_else_are_refused(bad):
    with pytest.raises(ValidationError):
        Request.model_validate(bad)


def test_the_cli_reads_json_and_reports_failures(host, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(WANT.model_dump_json()))
    assert resolver.cli() == 0
    assert json.loads(capsys.readouterr().out)["resolved"] == ["10.96.0.10"]
    monkeypatch.setattr("sys.stdin", io.StringIO('{"zone": "a b"}'))
    assert resolver.cli() == 1


def test_resolved_restart_failure_is_reported(host, monkeypatch, capsys):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)

    def fail(argv, **kw):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(resolver.subprocess, "run", fail)
    monkeypatch.setattr("sys.stdin", io.StringIO(WANT.model_dump_json()))
    assert resolver.cli() == 1


def test_the_agent_runs_only_the_bare_command():
    owned = "/opt/opstend/current/bin/opstend"
    agent.check([owned, "resolver-apply"])
    for bad in (
        [owned, "resolver-apply", "--file", "/etc/passwd"],
        ["resolvectl", "dns", "eth0", "1.1.1.1"],
    ):
        with pytest.raises(PermissionError):
            agent.check(bad)


def _reply(ident: int, code: int = 0, addresses: tuple[str, ...] = ()) -> bytes:
    import socket
    import struct

    q = resolver.question("ipa01.ipa.home.arpa", ident)[12:]
    head = struct.pack("!HHHHHH", ident, 0x8180 | code, 1, len(addresses), 0, 0)
    answers = b"".join(
        b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(a) for a in addresses
    )
    return head + q + answers


def test_a_name_found_by_the_host_needs_no_probe(host):
    assert "probes" not in resolver.apply(WANT)


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            lambda i: _reply(i, addresses=("10.96.0.10",)),
            {"answer": "addresses", "addresses": ["10.96.0.10"]},
        ),
        (lambda i: _reply(i, code=5), {"answer": "refused"}),
        (lambda i: _reply(i, code=3), {"answer": "nxdomain"}),
        (lambda i: _reply(i ^ 1), {"answer": "garbled"}),  # the reply to another question
    ],
)
def test_a_host_that_finds_nothing_asks_each_server_directly(host, monkeypatch, reply, expected):
    monkeypatch.setattr(resolver.socket, "getaddrinfo", _no_name)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    asked = []

    def exchange(server, packet, timeout):
        asked.append((server, packet[12:]))
        return reply(int.from_bytes(packet[:2], "big"))

    monkeypatch.setattr(resolver, "_exchange", exchange)
    out = resolver.apply(WANT)
    assert out["resolved"] == []
    assert out["probes"] == [{"server": "10.96.0.10", **expected}]
    assert asked == [("10.96.0.10", resolver.question("ipa01.ipa.home.arpa", 0)[12:])]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (TimeoutError(), {"answer": "silent"}),
        (
            OSError(101, "Network is unreachable"),
            {"answer": "unreachable", "error": "Network is unreachable"},
        ),
    ],
)
def test_a_server_that_does_not_reply_is_told_apart(host, monkeypatch, error, expected):
    monkeypatch.setattr(resolver.socket, "getaddrinfo", _no_name)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)

    def exchange(server, packet, timeout):
        raise error

    monkeypatch.setattr(resolver, "_exchange", exchange)
    assert resolver.apply(WANT)["probes"] == [{"server": "10.96.0.10", **expected}]


def test_the_lookup_is_tried_twice(host, monkeypatch):
    calls = []

    def once_late(*a, **k):
        calls.append(a[0])
        if len(calls) == 1:
            raise OSError("not yet")
        return [(2, 1, 6, "", ("10.96.0.10", 0))]

    monkeypatch.setattr(resolver.socket, "getaddrinfo", once_late)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    assert resolver.apply(WANT)["resolved"] == ["10.96.0.10"]
    assert len(calls) == 2


def _no_name(*a, **k):
    raise OSError("no such name")


# Containers: Podman's DNS (aardvark-dns) asks only the first server of the host and
# hands on its answer. The Directory refuses every name outside its zone, so containers
# keep the servers the host had before it.

OTHERS = (
    "nameserver 192.0.2.1\n"
    "nameserver not-an-address\n"
    "nameserver 127.0.0.1\n"  # a resolver on the host's loopback: not one for containers
    "nameserver 10.96.0.10\n"  # the Directory itself
    "nameserver 2001:db8::53\n"
    "nameserver 192.0.2.1\n"
    "nameserver 192.0.2.2\n"
    "nameserver 192.0.2.3\n"  # a fourth: containers take three
    "options edns0\n"
)


def test_containers_ask_the_servers_the_host_had_in_order(host):
    host.write_text(OTHERS)
    out = resolver.apply(WANT)
    assert resolver.CONTAINERS_DNS.read_text().splitlines()[-2:] == [
        "[containers]",
        'dns_servers = ["192.0.2.1", "2001:db8::53", "192.0.2.2"]',
    ]
    assert resolver.CONTAINERS_DNS.stat().st_mode & 0o777 == 0o644
    assert out["containers"] == {"servers": ["192.0.2.1", "2001:db8::53", "192.0.2.2"],
                                 "networks": 0}  # fmt: skip
    assert host.read_text().splitlines()[1] == "nameserver 10.96.0.10"


def test_a_host_with_no_other_server_writes_nothing_for_containers_and_says_so(host, podman):
    host.write_text("nameserver 127.0.0.1\nsearch example.org\n")
    podman.networks = {"opstend-wl-app": network("opstend-wl-app")}
    out = resolver.apply(WANT)
    assert not resolver.CONTAINERS_DNS.exists()
    assert out["containers"] == {"servers": [], "networks": 0}
    assert podman.updates() == []


def test_the_containers_drop_in_is_as_readable_as_the_configuration_it_adds_to(host, podman):
    """Podman reads the drop-in for every user, so it takes the permissions of
    containers.conf; what only root reads (the record of added servers) stays 0600."""
    resolver.CONTAINERS_CONF[0].chmod(0o640)
    host.write_text("nameserver 192.0.2.1\n")
    podman.networks = {"opstend-wl-app": network("opstend-wl-app")}
    resolver.apply(WANT)
    assert resolver.CONTAINERS_DNS.stat().st_mode & 0o777 == 0o640
    assert resolver.CONTAINERS_STATE.stat().st_mode & 0o777 == 0o600


def test_every_network_gets_only_the_servers_it_lacks(host, podman):
    """A network's servers only tell aardvark-dns where to forward: internal networks and
    the way to the Directory get them too (a proxy asks its internal network first)."""
    host.write_text("nameserver 192.0.2.1\nnameserver 192.0.2.53\n")
    podman.networks = {
        n["name"]: n
        for n in (
            network("opstend-wl-app"),
            network("opstend-wl-has", servers=["192.0.2.53"]),
            network("opstend-wl-done", servers=["192.0.2.1", "192.0.2.53"]),
            network("opstend-wl-locked", internal=True),
            network("opstend-wl-locked-dir", **{"opstend.ways": "yes"}),
            network("podman", dns=False),  # no aardvark-dns: containers use resolv.conf
            network("someone-else"),
        )
    }
    out = resolver.apply(WANT)
    both = ["--dns-add", "192.0.2.1", "--dns-add", "192.0.2.53"]
    assert sorted(podman.updates()) == [
        ["podman", "network", "update", "opstend-wl-app", *both],
        ["podman", "network", "update", "opstend-wl-has", "--dns-add", "192.0.2.1"],
        ["podman", "network", "update", "opstend-wl-locked", *both],
        ["podman", "network", "update", "opstend-wl-locked-dir", *both],
        ["podman", "network", "update", "someone-else", *both],
    ]
    assert out["containers"]["networks"] == 5
    assert podman.networks["opstend-wl-has"]["network_dns_servers"] == ["192.0.2.53", "192.0.2.1"]


def test_servers_set_by_hand_with_the_same_drop_in_are_taken_over(host, podman):
    """A node where a person put the fix in place before: nothing is added twice, and
    taking the Directory out removes it all."""
    host.write_text(resolver.with_block("nameserver 192.0.2.1\n", WANT))
    resolver.CONTAINERS_DNS.parent.mkdir(parents=True)
    resolver.CONTAINERS_DNS.write_text('[containers]\ndns_servers = ["192.0.2.1"]\n')
    podman.networks = {
        "opstend-wl-app": network("opstend-wl-app", servers=["192.0.2.1"]),
        "opstend-wl-locked": network("opstend-wl-locked", internal=True),
        "mine": network("mine", servers=["192.0.2.9"]),
    }
    out = resolver.apply(WANT)
    assert podman.updates() == [
        ["podman", "network", "update", "opstend-wl-locked", "--dns-add", "192.0.2.1"],
        ["podman", "network", "update", "mine", "--dns-add", "192.0.2.1"],
    ]
    assert out["containers"] == {"servers": ["192.0.2.1"], "networks": 2}
    resolver.apply(Request())
    assert [n.get("network_dns_servers") for n in podman.networks.values()] == [
        None,
        None,
        ["192.0.2.9"],
    ]
    assert not resolver.CONTAINERS_DNS.exists()


def test_applying_twice_changes_nothing_more(host, podman):
    host.write_text("nameserver 192.0.2.1\n")
    podman.networks = {"opstend-wl-app": network("opstend-wl-app")}
    resolver.apply(WANT)
    written = resolver.CONTAINERS_DNS.stat().st_mtime_ns
    calls = len(podman.updates())
    out = resolver.apply(WANT)
    assert len(podman.updates()) == calls == 1
    assert out["containers"] == {"servers": ["192.0.2.1"], "networks": 0}
    assert resolver.CONTAINERS_DNS.stat().st_mtime_ns == written
    assert podman.networks["opstend-wl-app"]["network_dns_servers"] == ["192.0.2.1"]


def test_removing_takes_back_exactly_what_was_added(host, podman):
    before = "nameserver 192.0.2.1\nnameserver 192.0.2.53\n"
    host.write_text(before)
    podman.networks = {
        "opstend-wl-app": network("opstend-wl-app"),
        "opstend-wl-has": network("opstend-wl-has", servers=["192.0.2.53"]),
    }
    resolver.apply(WANT)
    podman.networks["opstend-wl-new"] = network("opstend-wl-new")  # made afterwards
    out = resolver.apply(Request())
    assert host.read_text() == before
    assert not resolver.CONTAINERS_DNS.exists()
    assert not resolver.CONTAINERS_STATE.exists()
    assert podman.networks["opstend-wl-has"]["network_dns_servers"] == ["192.0.2.53"]
    assert "network_dns_servers" not in podman.networks["opstend-wl-app"]
    assert podman.updates()[-2:] == [
        ["podman", "network", "update", "opstend-wl-app",
         "--dns-drop", "192.0.2.1", "--dns-drop", "192.0.2.53"],
        ["podman", "network", "update", "opstend-wl-has", "--dns-drop", "192.0.2.1"],
    ]  # fmt: skip
    assert out["containers"] == {"servers": [], "networks": 2}


def test_servers_the_host_no_longer_has_are_taken_back(host, podman):
    host.write_text("nameserver 192.0.2.1\n")
    podman.networks = {"opstend-wl-app": network("opstend-wl-app")}
    resolver.apply(WANT)
    host.write_text(resolver.with_block("nameserver 192.0.2.2\n", WANT))
    out = resolver.apply(WANT)
    assert podman.updates()[-1] == ["podman", "network", "update", "opstend-wl-app",
                                    "--dns-drop", "192.0.2.1", "--dns-add", "192.0.2.2"]  # fmt: skip
    assert podman.networks["opstend-wl-app"]["network_dns_servers"] == ["192.0.2.2"]
    assert 'dns_servers = ["192.0.2.2"]' in resolver.CONTAINERS_DNS.read_text()
    assert out["containers"] == {"servers": ["192.0.2.2"], "networks": 1}


def test_a_linked_containers_conf_d_is_refused_before_anything_changes(tmp_path, host, podman):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    conf_d = resolver.CONTAINERS_DNS.parent
    conf_d.parent.mkdir(parents=True)
    conf_d.symlink_to(elsewhere)
    before = host.read_text()
    with pytest.raises(RuntimeError, match="symbolic link"):
        resolver.apply(WANT)
    assert host.read_text() == before
    assert list(elsewhere.iterdir()) == []
    assert podman.calls == []
    resolver.apply(Request())  # taking it out still works: nothing was written there
    assert list(elsewhere.iterdir()) == []


def test_a_linked_drop_in_is_refused(tmp_path, host):
    target = tmp_path / "target.conf"
    target.write_text("")
    resolver.CONTAINERS_DNS.parent.mkdir(parents=True)
    resolver.CONTAINERS_DNS.symlink_to(target)
    with pytest.raises(RuntimeError, match="symbolic link"):
        resolver.apply(WANT)
    assert target.read_text() == ""


def test_a_host_without_podman_still_gets_the_drop_in(host, monkeypatch):
    def missing(argv, **kw):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(resolver.subprocess, "run", missing)
    out = resolver.apply(WANT)
    assert resolver.CONTAINERS_DNS.exists()
    assert out["containers"] == {"servers": ["1.1.1.1"], "networks": 0}


def test_a_network_podman_does_not_update_is_reported(host, podman, monkeypatch):
    podman.networks = {"opstend-wl-app": network("opstend-wl-app")}

    def refuse(argv, **kw):
        if argv[1:3] == ["network", "update"]:
            return subprocess.CompletedProcess(argv, 125, "", "no such network")
        return podman(argv, **kw)

    monkeypatch.setattr(resolver.subprocess, "run", refuse)
    out = resolver.apply(WANT)
    assert out["containers"] == {"servers": ["1.1.1.1"], "networks": 0,
                                 "failed": ["opstend-wl-app"]}  # fmt: skip


def test_with_systemd_resolved_containers_are_left_alone(host, podman, monkeypatch):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    ran = []
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: ran.append(argv))
    out = resolver.apply(WANT)
    assert ran == [["systemctl", "restart", "systemd-resolved"]]
    assert not resolver.CONTAINERS_DNS.exists() and not resolver.CONTAINERS_STATE.exists()
    assert "containers" not in out


STATUS = """Global
           Protocols: -LLMNR -mDNS +DNSOverTLS DNSSEC=no/unsupported
    resolv.conf mode: stub
  Current DNS Server: 10.96.0.10
         DNS Servers: 10.96.0.10
          DNS Domain: ~ipa.home.arpa

Link 2 (eth0)
    Current Scopes: DNS
         Protocols: +DefaultRoute -LLMNR -mDNS +DNSOverTLS DNSSEC=no/unsupported
       DNS Servers: 9.9.9.9
        DNS Domain: ~.
      Search Domains: example.org
"""


def test_systemd_resolved_says_why_it_found_nothing(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    monkeypatch.setattr(resolver.socket, "getaddrinfo", _no_name)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    monkeypatch.setattr(resolver, "_exchange", lambda *a: _reply(int.from_bytes(a[1][:2], "big"),
                                                                 addresses=("10.96.0.10",)))  # fmt: skip
    ran = []

    def run(argv, **kw):
        ran.append(argv)
        if argv[:2] == ["resolvectl", "query"]:
            return subprocess.CompletedProcess(argv, 1, "", "ipa01.ipa.home.arpa: resolve call "
                                               "failed: All attempts to contact name servers "
                                               "or networks failed\n")  # fmt: skip
        if argv[:2] == ["resolvectl", "status"]:
            return subprocess.CompletedProcess(argv, 0, STATUS, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(resolver.subprocess, "run", run)
    out = resolver.apply(WANT)
    assert ["resolvectl", "query", "--cache=no", "--legend=no", "-4", "ipa01.ipa.home.arpa"] in ran
    view = out["resolvectl"]
    assert view["query"] == (
        "ipa01.ipa.home.arpa: resolve call failed: All attempts to contact name servers "
        "or networks failed"
    )
    assert view["status"][:2] == [
        "Global: Protocols: -LLMNR -mDNS +DNSOverTLS DNSSEC=no/unsupported",
        "Global: resolv.conf mode: stub",
    ]
    assert "Link 2 (eth0): DNS Domain: ~." in view["status"]
    assert not any("Search Domains" in line for line in view["status"])


def test_without_resolvectl_the_view_is_empty(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    monkeypatch.setattr(resolver.socket, "getaddrinfo", _no_name)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    monkeypatch.setattr(resolver, "_exchange", lambda *a: (_ for _ in ()).throw(TimeoutError()))

    def run(argv, **kw):
        if argv[0] == "resolvectl":
            raise FileNotFoundError("resolvectl")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(resolver.subprocess, "run", run)
    assert resolver.apply(WANT)["resolvectl"] == {"query": "", "status": []}


def test_a_host_without_systemd_resolved_gives_no_view(host, monkeypatch):
    monkeypatch.setattr(resolver.socket, "getaddrinfo", _no_name)
    monkeypatch.setattr(resolver.time, "sleep", lambda s: None)
    monkeypatch.setattr(resolver, "_exchange", lambda *a: (_ for _ in ()).throw(TimeoutError()))
    assert "resolvectl" not in resolver.apply(WANT)


def test_the_drop_in_directory_is_readable_whatever_the_umask(tmp_path, monkeypatch, host):
    """The agent runs with UMask=0077; systemd-resolved reads its drop-ins as its own user."""
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: None)
    conf = tmp_path / "systemd"
    conf.mkdir()
    conf.chmod(0o755)
    monkeypatch.setattr(resolver, "DROPIN", conf / "resolved.conf.d" / "opstend-directory.conf")
    old = os.umask(0o077)
    try:
        out = resolver.apply(WANT)
    finally:
        os.umask(old)
    assert stat.S_IMODE(resolver.DROPIN.parent.stat().st_mode) == 0o755
    assert "repaired" not in out


def test_a_drop_in_directory_others_cannot_read_is_repaired(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: None)
    conf = tmp_path / "systemd"
    (conf / "resolved.conf.d").mkdir(parents=True)
    conf.chmod(0o755)
    (conf / "resolved.conf.d").chmod(0o700)  # what an earlier version left
    monkeypatch.setattr(resolver, "DROPIN", conf / "resolved.conf.d" / "opstend-directory.conf")
    out = resolver.apply(WANT)
    assert stat.S_IMODE(resolver.DROPIN.parent.stat().st_mode) == 0o755
    assert out["repaired"] == [str(conf / "resolved.conf.d")]


def test_a_private_directory_above_is_not_widened(tmp_path, monkeypatch, host):
    monkeypatch.setattr(resolver, "_resolved", lambda: True)
    monkeypatch.setattr(resolver.subprocess, "run", lambda argv, **kw: None)
    conf = tmp_path / "private"
    (conf / "resolved.conf.d").mkdir(parents=True)
    conf.chmod(0o700)
    (conf / "resolved.conf.d").chmod(0o700)
    monkeypatch.setattr(resolver, "DROPIN", conf / "resolved.conf.d" / "opstend-directory.conf")
    assert "repaired" not in resolver.apply(WANT)
    assert stat.S_IMODE(resolver.DROPIN.parent.stat().st_mode) == 0o700


def test_the_containers_drop_in_directory_is_readable_whatever_the_umask(tmp_path, host):
    conf = tmp_path / "containers"
    conf.mkdir()
    conf.chmod(0o755)
    old = os.umask(0o077)
    try:
        resolver.apply(WANT)
    finally:
        os.umask(old)
    assert stat.S_IMODE(resolver.CONTAINERS_DNS.parent.stat().st_mode) == 0o755
