"""Generated TCP ingress is checked before a sealed application is called running."""

import subprocess
from contextlib import nullcontext

import pytest

from opstend.agent import check
from opstend.deploy.spec import Exposure, PortSpec, ServiceSpec
from opstend.workloads import ingress
from opstend.workloads.models import Workload
from opstend.workloads.plan import podman_plan, removal_plan


def test_the_forwarder_is_confined_and_joins_both_networks_at_start():
    w = Workload(
        id="vault", name="Vault",
        services=[ServiceSpec(name="app", ports=[PortSpec(container=8200, exposure=Exposure.LAN)])],
    )  # fmt: skip
    plan = podman_plan(w, "10.0.0.4", [])
    sidecar = next(step.argv for step in plan if "vault-in-8200" in step.argv)
    assert "--cap-drop=ALL" in sidecar and "--security-opt=no-new-privileges" in sidecar
    assert "--read-only" in sidecar
    networks = [sidecar[i + 1] for i, arg in enumerate(sidecar) if arg == "--network"]
    assert networks == [w.entry_network(), w.network_name]
    assert "10.0.0.4:8200:8200/tcp" in sidecar
    assert "--health-cmd" in sidecar
    # Checked now and then, so `podman ps` shows healthy (or not) and never stays at
    # "starting" (seen live for nine hours).
    assert f"--health-interval={ingress.HEALTH_EVERY}" in sidecar
    assert not any(arg == "--health-interval=disable" for arg in sidecar)
    cfg = ingress.config_name(w.id, 8200)
    assert any(step.creates == cfg and "app:8200" in (step.stdin_text or "") for step in plan)
    assert any(step.argv == ["podman", "secret", "rm", cfg] for step in removal_plan(w))
    # Every command must also work through the actual Linux agent's allowlist.
    for step in plan:
        check(step.argv)


@pytest.mark.parametrize(
    ("state", "binding", "socket_ok", "backend_ok", "error"),
    [
        ("vault true 0", "127.0.0.1:8200", True, True, ""),
        ("vault false 132", "127.0.0.1:8200", True, True, "exit code 132"),
        ("vault true 0", "0.0.0.0:8200", True, True, "has no published TCP port"),
        ("vault true 0", "127.0.0.1:8200", False, True, "does not answer"),
        ("vault true 0", "127.0.0.1:8200", True, False, "cannot reach its service"),
    ],
)
def test_probe_verifies_the_published_socket_and_the_target(
    monkeypatch, state, binding, socket_ok, backend_ok, error
):
    calls = []

    def podman(*args):
        calls.append(args)
        result = {
            "container": (0, state), "port": (0, binding), "healthcheck": (int(not backend_ok), "")
        }[args[0]]  # fmt: skip
        return subprocess.CompletedProcess(args, *result, "")

    def connect(target, *, timeout):
        assert target == ("127.0.0.1", 8200)
        if not socket_ok:
            raise ConnectionRefusedError()
        return nullcontext()

    monkeypatch.setattr(ingress, "_podman", podman)
    monkeypatch.setattr(ingress.socket, "create_connection", connect)
    request = ingress.Probe.model_validate(
        {"workload": "vault", "address": "127.0.0.1", "port": 8200}
    )
    problem = ingress.probe(request)
    assert (error in problem) if error else (problem == "")
    if state == "vault false 132":
        assert len(calls) == 1


@pytest.mark.parametrize(("socket_ok", "error"), [(True, ""), (False, "does not answer")])
def test_probe_of_a_forwarder_in_the_hosts_network_asks_the_port(monkeypatch, socket_ok, error):
    """It publishes nothing: it listens on the address itself (#926)."""

    def podman(*args):
        out = {"port": "", "healthcheck": ""}.get(args[0], "vault true 0")
        if "{{.HostConfig.NetworkMode}}" in args:
            out = "host\n"
        return subprocess.CompletedProcess(args, 0, out, "")

    def connect(target, *, timeout):
        assert target == ("10.0.0.1", 8200)
        if not socket_ok:
            raise ConnectionRefusedError()
        return nullcontext()

    monkeypatch.setattr(ingress, "_podman", podman)
    monkeypatch.setattr(ingress.socket, "create_connection", connect)
    wanted = {"workload": "vault", "address": "10.0.0.1", "port": 8200}
    problem = ingress.probe(ingress.Probe.model_validate(wanted))
    assert (error in problem) if error else (problem == "")


def test_forwarders_made_before_get_their_health_checked_now_and_then(monkeypatch):
    """Forwarders made by earlier versions had no interval: after a restart of the
    container Podman showed "starting" for good. The agent gives them one when it starts."""
    calls = []
    inspected = {
        "vault-in-8200": "vault-in-8200 0s vault",  # made before: no interval
        "notes-in-443": "notes-in-443 1m0s notes",  # made now
        "someone-in-80": "someone-in-80 0s other",  # not the forwarder of its workload
    }

    def podman(*args):
        calls.append(args)
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, "podman version 5.4.2\n", "")
        if args[0] == "ps":
            names = "vault-server\nvault-in-8200\nnotes-in-443\nsomeone-in-80\nold-in-22\n"
            return subprocess.CompletedProcess(args, 0, names, "")
        if args[0] == "container":
            name = args[-1]
            if name not in inspected:  # no health check at all: Podman's template fails
                return subprocess.CompletedProcess(args, 125, "", "nil pointer evaluating")
            return subprocess.CompletedProcess(args, 0, inspected[name] + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(ingress, "_podman", podman)
    assert ingress.schedule_health_checks() == ["vault-in-8200"]
    assert ("update", f"--health-interval={ingress.HEALTH_EVERY}", "vault-in-8200") in calls
    assert [c for c in calls if c[0] == "update"] == [
        ("update", f"--health-interval={ingress.HEALTH_EVERY}", "vault-in-8200")
    ]
    assert not any("vault-server" in c for c in calls if c[0] == "container")


def test_an_older_podman_or_none_changes_nothing(monkeypatch):
    def missing(*args):
        raise FileNotFoundError("podman")

    monkeypatch.setattr(ingress, "_podman", missing)
    assert ingress.schedule_health_checks() == []

    calls = []

    def old(*args):
        calls.append(args)
        if args == ("--version",):
            return subprocess.CompletedProcess(args, 0, "podman version 5.2.5\n", "")
        if args[0] == "ps":
            return subprocess.CompletedProcess(args, 0, "vault-in-8200\n", "")
        return subprocess.CompletedProcess(args, 0, "vault-in-8200 0s vault", "")

    monkeypatch.setattr(ingress, "_podman", old)
    assert ingress.schedule_health_checks() == []
    assert calls == [("--version",)], "older than 5.3: a job in the maintenance window does it"


def test_which_podman_changes_a_health_check_in_place():
    assert ingress.updates_health("podman version 5.3.0")
    assert ingress.updates_health("podman version 6.0.1")
    assert not ingress.updates_health("podman version 5.2.5")
    assert not ingress.updates_health("podman version 4.9.3")
    assert not ingress.updates_health("")


def test_a_port_that_asks_for_it_gets_the_clients_address_passed_on():
    w = Workload(
        id="vault", name="Vault",
        services=[ServiceSpec(name="app", ports=[
            PortSpec(container=8200, exposure=Exposure.LAN, proxy_protocol="v1"),
            PortSpec(container=80, exposure=Exposure.LAN),
        ])],
    )  # fmt: skip
    text = {s.creates: s.stdin_text for s in podman_plan(w, "10.0.0.4", []) if s.creates}
    assert (
        "server app app:8200 resolvers podman init-addr none send-proxy"
        in text[ingress.config_name(w.id, 8200)]
    )
    assert "send-proxy" not in text[ingress.config_name(w.id, 80)]


def test_a_forwarder_on_the_server_gives_up_on_a_silent_machine_quickly():
    """A client is not left waiting for a machine that drops what is sent to it: two tries
    of three seconds. Forwarders that resolve a service by name stay as they were."""
    on_server = ingress.config("app", 1883, "192.168.122.50", 1883, bind="10.0.0.1:1883")
    assert "  timeout connect 3s\n" in on_server and "  retries 1\n" in on_server
    named = ingress.config("app", 1883)
    assert "  timeout connect 5s\n" in named and "retries" not in named
