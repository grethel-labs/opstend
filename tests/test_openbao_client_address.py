"""OpenBao takes a client's address from its forwarder alone (#660)."""

from __future__ import annotations

import ipaddress
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend import appaccess, secretstore
from opstend.adapters.runner import Result
from opstend.workloads.catalog import load_builtin

ADAPTER = load_builtin()["openbao"]
AWK = next(f.content for f in ADAPTER.files if f.path.endswith("without-host.awk"))


def believed(tmp_path: Path, routes: str, resolv: str) -> str:
    script, names = tmp_path / "s.awk", tmp_path / "resolv.conf"
    script.write_text(AWK)
    names.write_text(resolv)
    done = subprocess.run(
        [shutil.which("awk") or "awk", "-f", str(script), str(names), "-"],
        input=routes,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def addresses(listed: str) -> set:
    return {a for x in listed.split(",") if x for a in ipaddress.ip_network(x)}


@pytest.mark.parametrize(
    "network, host",
    [
        ("10.89.0.0/24", "10.89.0.1"),
        ("10.77.0.0/24", "10.77.0.200"),  # Podman lets a network have any gateway
        ("10.77.0.0/30", "10.77.0.2"),
        ("172.16.0.0/20", "172.16.15.255"),
        ("fd12:3456::/120", "fd12:3456::1"),
    ],
)
def test_the_whole_network_but_the_hosts_address(tmp_path, network, host):
    net = ipaddress.ip_network(network)
    routes = f"{network} dev eth0 scope link  src {net[-2]}\n"
    listed = believed(tmp_path, routes, f"search dns.podman\nnameserver {host}\n")
    assert addresses(listed) == set(net) - {ipaddress.ip_address(host)}


def test_a_network_whose_host_address_is_not_known_is_left_out(tmp_path):
    routes = (
        "10.89.0.0/24 dev eth0 scope link  src 10.89.0.2\n"
        "10.90.0.0/24 dev eth1 scope link  src 10.90.0.2\n"
        "fe80::/64 dev eth0 metric 256\n"
        "default via 10.89.0.1 dev eth0\n"
    )
    listed = believed(tmp_path, routes, "nameserver 10.89.0.1\n")
    assert addresses(listed) == set(ipaddress.ip_network("10.89.0.0/24")) - {
        ipaddress.ip_address("10.89.0.1")
    }
    assert believed(tmp_path, routes, "nameserver 9.9.9.9\n") == ""
    assert believed(tmp_path, routes, "") == ""


@pytest.mark.parametrize("in_podman", [True, False])
def test_outside_podman_nobody_is_believed(tmp_path, in_podman):
    start = ADAPTER.services[0].command[-1]
    script, names, marker = tmp_path / "s.awk", tmp_path / "resolv.conf", tmp_path / "env"
    script.write_text(AWK)
    names.write_text("nameserver 10.89.0.1\n")
    config = tmp_path / "opstend.hcl"
    config.write_text('  proxy_protocol_authorized_addrs = "127.0.0.1/32"\n')
    if in_podman:
        marker.write_text("")
    ip = tmp_path / "ip"
    ip.write_text('#!/bin/sh\n[ "$1" = -4 ] && echo "10.89.0.0/30 dev eth0 scope link"\n')
    ip.chmod(0o755)
    for old, new in (
        ("/run/.containerenv", str(marker)),
        ("/etc/resolv.conf", str(names)),
        ("/openbao/config/without-host.awk", str(script)),
        ("/openbao/config/opstend.hcl", str(config)),
        ("/tmp/tls", str(tmp_path / "tls")),
        ('exec bao server -config="$config"', 'cat "$config"'),
    ):
        assert old in start
        start = start.replace(old, new)
    done = subprocess.run(
        ["/bin/sh", "-c", start],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "TLS_CERT": "c", "TLS_KEY": "k"},
        capture_output=True,
        text=True,
        check=True,
    )
    wanted = "10.89.0.0/32,10.89.0.2/31" if in_podman else "127.0.0.1/32"
    assert f'= "{wanted}"' in done.stdout


def _rt(monkeypatch, *, listed: str, seen: str):
    w = SimpleNamespace(
        id="openbao",
        host_id="linux:a",
        network_name="opstend-wl-openbao",
        files=[{"path": "/openbao/config/without-host.awk"}],
        services=[SimpleNamespace(name="server")],
        container=lambda name: f"openbao-{name}",
    )

    async def run(argv, **_):
        out = (
            "10.89.0.1 "
            if argv[1] == "network"
            else f"opstend: client addresses are believed from {listed}\n"
        )
        return Result(argv, 0, out, "")

    async def forwarder(rt, w):
        return {"10.89.0.3"}

    settings = secretstore.Settings(provider="managed", workload="openbao", unseal="manual")
    monkeypatch.setattr(secretstore, "load", lambda rt: settings)
    monkeypatch.setattr(secretstore, "client", lambda rt, s: object())
    monkeypatch.setattr(appaccess, "publishes_on_host", lambda w: True)
    monkeypatch.setattr(appaccess.ingress, "ports", lambda w: [1])
    monkeypatch.setattr(appaccess, "_forwarder_addresses", forwarder)
    monkeypatch.setattr(appaccess, "_address_seen", lambda bao: seen)
    return SimpleNamespace(host_runner=lambda h: SimpleNamespace(run=run)), w


@pytest.mark.parametrize(
    "listed, seen, problem",
    [
        ("10.89.0.2/31,10.89.0.4/30", "10.20.0.5", ""),
        ("10.89.0.0/24", "10.20.0.5", "from its host"),  # the host would be believed
        ("127.0.0.1/32", "10.89.0.3", "forwarder"),  # the forwarder would not be
        ("10.89.0.2/31", "", ""),  # cannot be told: the list is right
    ],
)
async def test_the_check_after_a_new_version(monkeypatch, listed, seen, problem):
    rt, w = _rt(monkeypatch, listed=listed, seen=seen)
    found = await appaccess.client_address_problem(rt, w)
    assert (problem in found) if problem else found == ""


async def test_an_earlier_version_of_the_adapter_is_not_checked(monkeypatch):
    rt, w = _rt(monkeypatch, listed="10.89.0.0/24", seen="10.89.0.3")
    w.files = []
    assert await appaccess.client_address_problem(rt, w) == ""
