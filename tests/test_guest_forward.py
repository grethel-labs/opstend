"""The ports of an application in a guest stay on its host."""

import pytest

from opstend import agent
from opstend.workloads import guest_forward, ingress
from test_move import workload


def test_the_forwarder_has_the_name_and_port_the_entry_expects():
    w = workload()
    ways = guest_forward.ways_for(w, {"broker": "192.168.1.60"})
    plan = guest_forward.forward_plan(w, "10.0.0.1", ways)
    run = next(c.argv for c in plan if c.argv[:2] == ["podman", "run"])
    assert ingress.container_name("mqtt", 1883) in run
    assert "10.0.0.1:1883:1883/tcp" in run
    assert guest_forward.network_name(w) in run and w.network_name not in run
    assert '["busybox", "nc", "-z", "-w", "2", "192.168.1.60", "1883"]' in run
    config = next(c.stdin_text for c in plan if c.stdin_text)
    assert "server app 192.168.1.60:1883 check" in config


def test_a_vm_publishes_the_port_the_host_did():
    w = workload(host_ports={"1883": 11883})
    (way,) = guest_forward.ways_for(w, {"*": "192.168.1.61"}, inside_ports=True)
    assert (way.port, way.target_port) == (1883, w.host_port(1883))


def test_an_unknown_address_is_refused_and_nothing_else_gets_into_the_config():
    with pytest.raises(ValueError, match="not known"):
        guest_forward.ways_for(workload(), {})
    with pytest.raises(ValueError):
        ingress.config("broker", 1883, "1.2.3.4\n  server x evil:1")


def test_the_way_to_the_entry_offers_the_caller_and_goes_on_without():
    got = ingress.config("server", 443, "192.168.1.60", 443, callers=True)
    told, plain = [x.split() for x in got.splitlines() if x.startswith("  server ")]
    assert told[1:4] == ["app", "192.168.1.60:443", "send-proxy-v2"]
    assert "check-send-proxy" in told  # the check asks for what the clients get
    assert plain == ["server", "plain", "192.168.1.60:443", "backup"]
    # A TLS port that did not understand the header does not answer plain HTTP with this.
    assert "http-check expect status 400" in got
    assert "tcp-request connection set-dst ipv4(192.0.0.8)" in got
    assert "proxy" not in ingress.config("server", 443, "192.168.1.60", 443)


def test_the_old_configuration_is_unchanged_without_an_address():
    assert "server app broker:1883 resolvers podman init-addr none" in ingress.config(
        "broker", 1883
    )


def test_removal_takes_forwarders_and_network():
    plan = guest_forward.removal_plan(workload())
    assert [c.argv[:3] for c in plan] == [
        ["podman", "rm", "-f"],
        ["podman", "secret", "rm"],
        ["podman", "network", "rm"],
        [guest_forward.OPSTEND, "isolate"],
    ]


def test_the_forwarders_network_may_reach_the_guest_before_they_start():
    """Closed like every network of an application, it could not reach the guest's
    private address once the host rebuilt its firewall."""
    w = workload()
    ways = guest_forward.ways_for(w, {"broker": "192.168.1.60"})
    argv = [c.argv for c in guest_forward.forward_plan(w, "10.0.0.1", ways)]
    name = guest_forward.network_name(w)
    removed = argv.index(["podman", "network", "rm", "-f", name])
    made = next(i for i, a in enumerate(argv) if a[:3] == ["podman", "network", "create"])
    isolated = argv.index([guest_forward.OPSTEND, "isolate"])
    run = next(i for i, a in enumerate(argv) if a[:2] == ["podman", "run"])
    assert removed < made < isolated < run, "an earlier network is replaced: it lacks the way"
    assert "opstend.reach=192.168.1.60/1883" in argv[made]


def test_the_knock_has_a_network_of_its_own_that_may_reach_the_guest():
    w = workload()
    plan = guest_forward.knock_plan(w, "192.168.1.60", 1883)
    create = plan[0]
    assert "opstend.reach=192.168.1.60/1883" in create
    name = create[-1]
    assert name != guest_forward.network_name(w), "the forwarders' network is not touched"
    assert [guest_forward.OPSTEND, "isolate"] in plan
    assert plan[-1] == ["podman", "network", "rm", "-f", name]


async def test_a_forwarder_made_again_is_in_the_networks_it_is_linked_to():
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager

    class Host(Runner):
        def __init__(self):
            super().__init__()
            self.calls: list[list[str]] = []

        async def run(self, argv, input_data=None, check=True, timeout=None, **_):
            self.calls.append(list(argv))
            out = "opstend-link-entry-media\n" if argv[:3] == ["podman", "network", "ls"] else ""
            return Result(list(argv), 0, out, "")

    w = workload()
    host = Host()
    ways = guest_forward.ways_for(w, {"broker": "192.168.1.60"})
    await manager.make_forwarders(w, host, "10.0.0.1", ways)
    (ls,) = [a for a in host.calls if a[:3] == ["podman", "network", "ls"]]
    assert f"label=opstend.link-to={w.id}" in ls
    runs = [a for a in host.calls if a[:2] == ["podman", "run"]]
    assert runs
    for run in runs:
        nets = [run[i + 1] for i, x in enumerate(run) if x == "--network"]
        # Its own network first: the way to the guest is the default route.
        assert nets == [guest_forward.network_name(w), "opstend-link-entry-media"]
    for argv in host.calls:
        agent.check(argv)


@pytest.mark.parametrize("there", [True, False])
async def test_the_image_of_the_forwarders_is_fetched_once_and_before_the_ports_close(there):
    """Seen live: the registry was asked for an image that was there, for 54 seconds, while
    nothing answered at the application's ports."""
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager

    class Host(Runner):
        def __init__(self):
            super().__init__()
            self.calls: list[list[str]] = []
            self.there = there

        async def run(self, argv, input_data=None, check=True, timeout=None, **_):
            self.calls.append(list(argv))
            if argv[:2] == ["podman", "pull"]:
                self.there = True
            missing = argv[:3] == ["podman", "image", "exists"] and not self.there
            return Result(list(argv), 1 if missing else 0, "", "")

        def pulls(self):
            return [a[-1] for a in self.calls if a[:2] == ["podman", "pull"]]

    w, host = workload(), Host()
    await manager.fetch_forwarder(w, host)  # Podman publishes itself: nothing to fetch
    assert host.calls == []
    w.runtime = "proxmox-lxc"
    await manager.fetch_forwarder(w, host)
    assert host.pulls() == ([] if there else [ingress.IMAGE])
    for argv in host.calls:
        agent.check(argv)
    host.calls.clear()
    ways = guest_forward.ways_for(w, {"broker": "192.168.1.60"})
    await manager.make_forwarders(w, host, "10.0.0.1", ways)
    assert host.pulls() == [] and any(a[:2] == ["podman", "run"] for a in host.calls)
    host.there = False  # removed since: it is fetched after all
    await manager.make_forwarders(w, host, "10.0.0.1", ways)
    assert host.pulls() == [ingress.IMAGE]


async def test_a_missing_image_that_cannot_be_fetched_is_named_with_what_it_is_for():
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager

    class Host(Runner):
        async def run(self, argv, input_data=None, check=True, timeout=None, **_):
            return Result(list(argv), 125, "", "Error: manifest unknown")

    w = workload()
    w.runtime = "proxmox-lxc"
    with pytest.raises(RuntimeError) as told:
        await manager.fetch_forwarder(w, Host())
    said = str(told.value)
    assert ingress.IMAGE in said and w.name in said and "manifest unknown" in said


async def test_a_forwarder_is_not_replaced_when_its_networks_cannot_be_asked():
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager

    class Host(Runner):
        def __init__(self):
            super().__init__()
            self.calls: list[list[str]] = []

        async def run(self, argv, input_data=None, check=True, timeout=None, **_):
            self.calls.append(list(argv))
            return Result(list(argv), 125, "", "Error: cannot connect to Podman")

    w, host = workload(), Host()
    ways = guest_forward.ways_for(w, {"broker": "192.168.1.60"})
    with pytest.raises(RuntimeError, match="cannot connect"):
        await manager.make_forwarders(w, host, "10.0.0.1", ways)
    assert len(host.calls) == 1


def test_a_job_that_makes_forwarders_anew_says_that_the_ports_go_away_for_a_moment():
    from opstend.workloads import manager

    w = workload()
    assert manager.interruption(w) == "", "published by Podman on the host itself"
    assert "unreachable for a moment" in manager.interruption(
        w.model_copy(update={"runtime": "proxmox-lxc"})
    )
