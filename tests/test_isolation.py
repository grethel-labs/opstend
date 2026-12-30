"""A compromised workload must not reach the host or the local network."""

import re
from fnmatch import fnmatch

import pytest

from opstend.workloads import isolation
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import NetworkPolicy
from opstend.workloads.plan import isolation_summary, podman_plan, removal_plan

NETWORKS = [
    {"name": "opstend-wl-a", "network_interface": "podman1", "labels": {"opstend.workload": "a"}},
    {
        "name": "opstend-wl-b",
        "network_interface": "podman2",
        "labels": {"opstend.workload": "b", "opstend.lan": "yes"},
    },
    {"name": "podman", "network_interface": "podman0", "labels": {}},
]


def chains(text):
    head, forward = text.split("chain forward")
    return head.split("chain input")[1], forward


def test_the_host_is_closed_to_every_workload_and_the_lan_unless_allowed():
    to_host, through = chains(isolation.rules(isolation.parse_networks(NETWORKS)))
    assert 'iifname { "podman1", "podman2" } drop' in to_host, "also for LAN-allowed workloads"
    assert to_host.index("th dport 53 accept") < to_host.index("} drop")
    assert "podman0" not in to_host, "other people's containers are not touched"
    drops = [line for line in through.splitlines() if "daddr" in line]
    assert len(drops) == 2 and all('"podman1"' in d and '"podman2"' not in d for d in drops)
    for private in ("10.0.0.0/8", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"):
        assert private in drops[0]
    assert "fe80::/10" in drops[1] and "fc00::/7" in drops[1]


def test_no_workload_network_means_no_table_and_odd_names_fail_closed():
    assert "chain" not in isolation.rules([])
    bad = [{"name": "x", "network_interface": 'a" accept', "labels": {"opstend.workload": "x"}}]
    with pytest.raises(RuntimeError, match="interface"):
        isolation.parse_networks(bad)


@pytest.mark.parametrize("egress", ["none", "allowlist", "internet"])
def test_every_network_is_closed_off_before_a_container_starts(egress):
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    w.network = NetworkPolicy(egress=egress, egress_hosts=["example.org"])
    plan = [c.argv for c in podman_plan(w, "10.0.0.2", [])]
    isolate = next(i for i, argv in enumerate(plan) if argv[-1] == "isolate")
    created = [i for i, argv in enumerate(plan) if argv[:3] == ["podman", "network", "create"]]
    first_container = next(
        i for i, argv in enumerate(plan) if argv[:2] in (["podman", "run"], ["podman", "create"])
    )
    assert created and max(created) < isolate < first_container
    command = podman_plan(w, "10.0.0.2", [])[isolate]
    assert command.check, "if the firewall cannot be set, nothing starts"
    # The outbound proxy uses a network of its own that is closed off too.
    assert not any(argv[:4] == ["podman", "network", "connect", "podman"] for argv in plan)
    assert not any("opstend.lan=yes" in argv for argv in plan)
    assert any(c.argv[-1] == "isolate" for c in removal_plan(w))


def test_lan_access_is_explicit_and_said_out_loud():
    catalog = load_builtin()
    allowed = {a.id for a in catalog.values() if a.network.lan}
    assert allowed == {"uptime-kuma", "home-assistant"}
    w = catalog["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    plan = [c.argv for c in podman_plan(w, "10.0.0.2", [])]
    assert any("opstend.lan=yes" in argv for argv in plan)
    first = isolation_summary(w)[0]
    assert not first["ok"] and "local network" in first["text"]
    w.network.lan = False
    assert isolation_summary(w)[0]["ok"]


async def test_the_outbound_proxy_fits_its_memory_and_is_checked(monkeypatch):
    """Regression (found in the lab): the proxy ran out of memory and nothing noticed."""
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager

    w = load_builtin()["jellyfin"].instantiate("jf", "Jellyfin", {}, {})
    plan = podman_plan(w, "10.0.0.2", [])
    proxy = next(c.argv for c in plan if "jf-egress" in c.argv and "run" in c.argv)
    assert "--ulimit=nofile=4096:4096" in proxy
    assert any("max_filedescriptors 4096" in (c.stdin_text or "") for c in plan)

    class Refused(Runner):
        async def run(self, argv, **kw):
            down = argv[-1] == "telnet://egress:3128"
            return Result(argv, 7 if down else 0, "\n200", "refused" if down else "")

    async def now(*_a):
        return None

    monkeypatch.setattr(manager.asyncio, "sleep", now)
    results = await manager.smoke_tests(w, Refused())
    w.tests = results
    again = await manager.smoke_tests(w, Refused())
    assert [r["ok"] for r in results if r["service"] == "egress"] == [False]
    assert len(again) == len(results), "the proxy check is not stored twice"


# --- rebuilt at every start ---------------------------------------------------------------
# Regression (found in the lab): after an update to a new release the table of the earlier
# release stayed. The agent only put it back when it was missing altogether.


def _host_with(monkeypatch, tmp_path, networks):
    """A host as `apply` sees it: root, Podman and nft there, `networks` in Podman."""
    import json
    import subprocess

    from opstend.entry import hostside
    from opstend.vpn import system

    loaded, boot = [], []

    def run(argv, **kw):
        if argv[:3] == ["podman", "network", "ls"]:
            out = json.dumps(networks)
        else:
            assert argv == ["nft", "-f", "-"], argv
            loaded.append(kw["input"])
            out = ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.shutil, "which", lambda tool: f"/usr/sbin/{tool}")
    monkeypatch.setattr(isolation.subprocess, "run", run)
    monkeypatch.setattr(isolation, "LOCK", tmp_path / "isolation.lock")
    monkeypatch.setattr(hostside, "stored", lambda: hostside.HostRules())
    monkeypatch.setattr(hostside, "stored_uses", lambda: hostside.HostRules())
    monkeypatch.setattr(system, "_service", lambda enable: boot.append(enable))
    return loaded, boot


def test_rebuilding_the_table_replaces_it_whole_and_twice_is_the_same(monkeypatch, tmp_path):
    loaded, boot = _host_with(monkeypatch, tmp_path, NETWORKS)
    first = isolation.apply()
    again = isolation.apply()
    assert first == again == "2 workload network(s) isolated, 1 may reach the LAN"
    assert len(loaded) == 2 and loaded[0] == loaded[1], "the same input gives the same table"
    # One load replaces what an earlier release built: create, delete, build anew.
    assert loaded[0].startswith(
        f"table inet {isolation.TABLE}\ndelete table inet {isolation.TABLE}\n"
    )
    assert '"podman1"' in loaded[0] and '"podman2"' in loaded[0]
    assert boot == [True, True], "the boot unit of this release is written again"


async def test_the_agent_rebuilds_the_firewall_when_it_starts_even_if_one_is_there(monkeypatch):
    import asyncio

    from opstend.agent import Agent
    from opstend.workloads import forwarding

    calls: list[str] = []
    rounds = 0

    def apply():
        calls.append("apply")
        if calls.count("apply") == 1:
            raise RuntimeError("podman is not ready yet")
        return "2 workload network(s) isolated, 1 may reach the LAN"

    def repair():
        calls.append("repair")
        return False  # the table is there: repair alone would never rebuild it

    async def sleep(_seconds):
        nonlocal rounds
        rounds += 1
        if rounds == 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(isolation, "apply", apply)
    monkeypatch.setattr(isolation, "repair", repair)
    monkeypatch.setattr(forwarding.Forwarding, "check", lambda self: calls.append("bridges"))
    monkeypatch.setattr("opstend.agent.asyncio.sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        await Agent()._isolation_watchdog(every=0)
    # A failed first try is tried again; once built, only a missing table is put back.
    assert [c for c in calls if c != "bridges"] == ["apply", "apply", "repair", "repair"]
    assert calls.count("bridges") == 4, "every round, also the one that failed"


async def test_a_node_that_starts_has_its_agent_rebuild_the_firewall(monkeypatch):
    """Also when only the service restarted: the agent was not restarted with it."""
    from opstend.adapters.runner import Result
    from opstend.config import Config
    from opstend.runtime import Runtime
    from opstend.workloads.plan import OPSTEND

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    done = "2 workload network(s) isolated, 1 may reach the LAN"
    answers = [ConnectionRefusedError("the agent restarts"), Result([], 1, "", "nft: busy"),
               Result([], 0, done, "")]  # fmt: skip
    asked = []

    class Agent:
        async def run(self, argv, check=True, timeout=None, **_):
            asked.append(argv)
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

    running = iter([False, True, True, True])
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"] if next(running) else [])
    monkeypatch.setattr(rt, "runner_for", lambda node_id: Agent())
    assert await rt._firewall_at_start(every=0, tries=5)
    assert asked == [[OPSTEND, "isolate"]] * 3, "waits for the agent, then tries until it worked"
    # Without an agent it gives up after its tries and asks nothing.
    asked.clear()
    monkeypatch.setattr(rt, "own_hosts", lambda: [])
    assert not await rt._firewall_at_start(every=0, tries=3)
    assert asked == []


def test_an_update_brings_the_boot_unit_of_the_new_release(tmp_path, monkeypatch):
    from opstend.updates import selfupdate

    units = tmp_path / "units"
    units.mkdir()
    source = tmp_path / "release/lib/python3.12/site-packages/opstend/service/systemd"
    source.mkdir(parents=True)
    for name in ("opstend.service", "opstend-agent.service", "opstend-vpn.service"):
        (source / name).write_text(f"[Unit]\nDescription=new {name}\n")
        (units / name).write_text(f"[Unit]\nDescription=old {name}\n")
    ran = []
    monkeypatch.setattr(selfupdate, "SYSTEMD", tmp_path)
    monkeypatch.setattr(selfupdate.subprocess, "run", lambda argv, **kw: ran.append(argv))
    selfupdate.install_units(tmp_path / "release", units)
    assert (units / "opstend-vpn.service").read_text().startswith("[Unit]\nDescription=new")
    assert ran == [["systemctl", "daemon-reload"]]


def test_on_openrc_the_service_scripts_of_the_release_are_brought_along(tmp_path, monkeypatch):
    from opstend.updates import selfupdate

    scripts = tmp_path / "init.d"
    scripts.mkdir()
    source = tmp_path / "release/lib/python3.12/site-packages/opstend/service/openrc"
    source.mkdir(parents=True)
    (source / "opstend").write_text('command_args="serve --config x"\nrespawn_max=0\n')
    (scripts / "opstend").write_text('command_args="serve --demo --config x"\n')
    (scripts / "opstend").chmod(0o755)
    monkeypatch.setattr(selfupdate, "SYSTEMD", tmp_path / "no-systemd")
    selfupdate.install_scripts(tmp_path / "release", scripts)
    wanted = 'command_args="serve --demo --config x"\nrespawn_max=0\n'
    assert (scripts / "opstend").read_text() == wanted
    assert (scripts / "opstend").stat().st_mode & 0o777 == 0o755
    assert [f.name for f in scripts.iterdir()] == ["opstend"], "nothing left beside it"
    assert not (scripts / "opstend-agent").exists(), "only what is installed"


def test_a_script_that_cannot_be_written_stays_as_it_was(tmp_path, monkeypatch):
    from opstend.updates import selfupdate

    scripts = tmp_path / "init.d"
    scripts.mkdir()
    source = tmp_path / "release/lib/python3.12/site-packages/opstend/service/openrc"
    source.mkdir(parents=True)
    (source / "opstend").write_text("new\n")
    (scripts / "opstend").write_text("old\n")
    monkeypatch.setattr(selfupdate, "SYSTEMD", tmp_path / "no-systemd")

    def full(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(selfupdate.os, "replace", full)
    with pytest.raises(OSError, match="disk full"):
        selfupdate.install_scripts(tmp_path / "release", scripts)
    assert (scripts / "opstend").read_text() == "old\n"
    assert [f.name for f in scripts.iterdir()] == ["opstend"]


def test_the_openrc_services_are_never_given_up_on():
    from importlib.resources import files

    for name in ("opstend", "opstend-agent"):
        assert "\nrespawn_max=0\n" in (files("opstend") / f"service/openrc/{name}").read_text()


PUBLISHED = {
    "name": "opstend-wl-c-pub",
    "network_interface": "podman3",
    "labels": {"opstend.workload": "c", "opstend.published": "yes"},
}


def test_a_network_for_published_ports_takes_new_connections_only_through_a_port():
    """It is not isolated by Podman, so that an application on the same host reaches the
    service at its published address; the table closes it as Podman would, except that way."""
    _, through = chains(isolation.rules(isolation.parse_networks([*NETWORKS, PUBLISHED])))
    closed = (
        'iifname { "podman1", "podman2" } oifname "podman3" ct state new ct status & dnat == 0 drop'
    )
    assert closed in through
    lines = [line.strip() for line in through.splitlines()]
    assert lines.index(closed) < min(i for i, line in enumerate(lines) if line.endswith("accept"))
    # Its own way out is closed like that of every other network.
    assert any('"podman3"' in line and "10.0.0.0/8" in line for line in lines)
    only = isolation.rules(isolation.parse_networks([PUBLISHED]))
    assert [x.strip() for x in only.splitlines() if "ct status" in x] == [
        routed_line('{ "podman3" }')
    ], "with no other network there is only the routed connection to keep out"


def routed_line(every):
    return (
        'iifname != "podman*" iifname != "cni-podman*" iifname != "docker0" '
        f"iifname != {every} oifname {every} ct state new ct status & dnat == 0 drop"
    )


def test_a_container_network_takes_no_connection_that_was_merely_routed_to_it():
    """Regression (#956): from outside the containers, only a published port leads in."""
    for networks in ([*NETWORKS, PUBLISHED], NETWORKS):
        found = isolation.parse_networks(networks)
        _, through = chains(isolation.rules(found))
        lines = [line.strip() for line in through.splitlines()]
        every = ", ".join(f'"{n.interface}"' for n in found)
        expected = routed_line("{ " + every + " }")
        assert expected in lines
        # Before anything that accepts: a way opened for a container network is not one in.
        assert lines.index(expected) < min(i for i, x in enumerate(lines) if x.endswith("accept"))
    # Networks OpsTend did not create are not closed.
    assert '"podman0"' not in isolation.rules(isolation.parse_networks(NETWORKS))


def test_also_networks_that_may_reach_the_local_network_take_no_routed_connection():
    lan = isolation.parse_networks([NETWORKS[1]])
    _, through = chains(isolation.rules(lan))
    assert routed_line('{ "podman2" }') in through


def test_opstends_own_bridges_of_any_name_are_no_routed_connection():
    """The older CNI backend names them `cni-podman1`, and a name can be chosen."""
    named = [
        {"name": n, "network_interface": i, "labels": {"opstend.workload": n}}
        for n, i in (("old", "cni-podman1"), ("chosen", "appbr"))
    ]
    _, through = chains(isolation.rules(isolation.parse_networks(named)))
    (line,) = [x.strip() for x in through.splitlines() if "ct status" in x]
    exempt = re.findall(r'iifname != (\{[^}]*\}|"[^"]*")', line)

    def dropped(source):
        """Whether the line takes a routed packet that arrives on this interface."""
        return not any(
            fnmatch(source, name) for part in exempt for name in re.findall(r'"([^"]*)"', part)
        )

    for own in ("cni-podman1", "appbr", "cni-podman7", "podman0", "docker0"):
        assert not dropped(own), own
    assert dropped("eth0") and dropped("br-lan")


def test_a_closed_network_reaches_only_the_addresses_and_ports_it_names():
    """The forwarders of an application in a guest of its own: the guest has a private
    address, which every other way of this network must not reach."""
    named = {
        "name": "opstend-wl-c-gin",
        "network_interface": "podman3",
        "labels": {
            "opstend.workload": "c",
            "opstend.reach": "10.95.0.200/5432,fd00::5/80,x/1,10.0.0.1/99999,10.0.0.2",
        },
    }
    _, through = chains(isolation.rules(isolation.parse_networks([*NETWORKS, named])))
    lines = through.splitlines()
    ways = [x.strip() for x in lines if "podman3" in x and "dport" in x]
    assert ways == [
        'iifname "podman3" ip daddr 10.95.0.200 tcp dport 5432 accept',
        'iifname "podman3" ip6 daddr fd00::5 tcp dport 80 accept',
    ]
    drop = next(i for i, x in enumerate(lines) if "ip daddr {" in x)
    assert all(lines.index(f"    {way}") < drop for way in ways)
    assert '"podman3"' in lines[drop], "everything else of the network stays closed"
