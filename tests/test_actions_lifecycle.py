"""Starting, stopping and consoles of applications go through the runtime interface,
in the order and with the fallbacks they had before."""

import pytest

from opstend import console
from opstend.workloads.backends.podman import PodmanBackend
from test_stopped_stays_stopped import Podman, app, backend_with, power


@pytest.fixture
def seen(monkeypatch):
    """What the actions asked of the Podman backend, in order."""
    calls: list[tuple] = []
    stop, policy = PodmanBackend.stop, PodmanBackend.set_restart_policy

    async def spy_stop(self, runner, names, **kw):
        calls.append(("stop", list(names)))
        await stop(self, runner, names, **kw)

    async def spy_policy(self, runner, name, value):
        calls.append(("policy", name, value))
        return await policy(self, runner, name, value)

    monkeypatch.setattr(PodmanBackend, "stop", spy_stop)
    monkeypatch.setattr(PodmanBackend, "set_restart_policy", spy_policy)
    return calls


async def test_lifecycle_stop_order(seen):
    w = app()
    podman = Podman(w)
    backend, _store = backend_with(w, podman)
    names = list(podman.containers)
    assert names[0].endswith("-egress")
    await power(backend, "stop")
    assert seen[0] == ("stop", list(reversed(names))), "entries first, the proxy last"
    assert seen[1:] == [("policy", n, "no") for n in names]
    assert podman.calls[0] == ["podman", "stop", *reversed(names)]


async def test_restart_policy_fallback(monkeypatch):
    """An agent that refuses the change: the containers are created again from the
    application's definition, stopped and with the policy `no`."""

    async def refused(self, runner, name, policy):
        raise PermissionError("podman update is not allowed through the agent")

    monkeypatch.setattr(PodmanBackend, "set_restart_policy", refused)
    w = app()
    podman = Podman(w)
    backend, store = backend_with(w, podman)
    await power(backend, "stop")
    created = [c for c in podman.calls if c[:2] == ["podman", "create"]]
    assert len(created) == len(podman.containers), "created again from the definition"
    assert all("--restart=no" in c for c in created)
    assert not any(c[:2] == ["podman", "update"] for c in podman.calls)
    assert store.get("workload", "who")["state"] == "stopped"
    podman.reboot()
    assert podman.up() == set()


def test_console_rejects_bad_name(monkeypatch):
    asked: list[tuple] = []
    original = PodmanBackend.console_argv

    def spy(self, name, command):
        asked.append((name, command))
        return original(self, name, command)

    monkeypatch.setattr(PodmanBackend, "console_argv", spy)
    for bad in ("container:../x", "container:-x", "container:a b"):
        with pytest.raises(ValueError, match="invalid container name"):
            console.command_for(bad)
        with pytest.raises(ValueError, match="invalid container name"):
            console.shell_argv(bad, "ls")
    assert asked == [], "nothing is built for a name that is not one"
    assert console.command_for("container:who-web")[:3] == ["podman", "exec", "-it"]
    assert console.shell_argv("container:who-web", "ls") == [
        "podman", "exec", "who-web", "sh", "-c", "ls",
    ]  # fmt: skip
    assert asked == [("who-web", None), ("who-web", "ls")]
