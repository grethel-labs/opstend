"""The ports of an application in a guest stay on its host."""

import pytest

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
    ]
