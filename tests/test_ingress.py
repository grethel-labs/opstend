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
    cfg = ingress.config_name(w.id, 8200)
    assert any(step.secret == cfg and "app:8200" in (step.stdin_text or "") for step in plan)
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
