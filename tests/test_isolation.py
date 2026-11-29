"""A compromised workload must not reach the host or the local network."""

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
    drops = [line for line in through.splitlines() if line.strip().endswith("drop")]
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
    first_container = next(i for i, argv in enumerate(plan) if argv[:2] == ["podman", "run"])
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
