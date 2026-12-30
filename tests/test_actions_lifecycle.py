"""Starting, stopping and consoles of applications go through the runtime interface,
in the order and with the fallbacks they had before."""

import asyncio

import pytest

from opstend import console
from opstend.proxmox import lxc_console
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
    # One by one, entries first and the proxy last: `podman stop` with several names
    # stops them all at once, so an application stopped after its database (seen live).
    # Each gets as long as a backup gives it before it is killed; the forwarders of the
    # ports, which keep no data and would wait for the public entry, less; the proxy none.
    stops = [("stop", [n]) for n in reversed(names)]
    assert seen[: len(names)] == stops, "entries first, the proxy last"
    assert seen[len(names) :] == [("policy", n, "no") for n in names]
    assert [argv for argv in podman.calls if argv[1] == "stop"] == [
        ["podman", "stop", "--time", "5" if "-in-" in n else "0" if n == names[0] else "30", n]
        for n in reversed(names)
    ]


def test_an_init_that_stays_root_can_stop_its_services():
    """Images whose init runs as root and its services as their own user (s6-overlay,
    supervisord: Paperless-ngx, seen live) need KILL to pass on the stop signal; without
    it every stop ends in a kill after the grace time. KILL reaches only processes in the
    container's own user and PID namespaces."""
    from opstend.agent_rules import SAFE_CAPS
    from opstend.workloads.plan import service_args

    w = app()
    args = service_args(w, w.services[0], "127.0.0.1", [], False)
    added = next(a for a in args if a.startswith("--cap-add="))
    assert "KILL" in added.removeprefix("--cap-add=").split(",")
    assert "KILL" in SAFE_CAPS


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
    # No Proxmox container of any name here: the real lookup reads this server's own.
    monkeypatch.setattr(lxc_console, "argv", lambda name, command: None)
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
    # Where the server has a Proxmox container of that name, it opens there.
    monkeypatch.setattr(lxc_console, "argv", lambda name, command: ["lxc-attach", name])
    assert console.command_for("container:who-web") == ["lxc-attach", "who-web"]
    assert console.shell_argv("container:who-web", "ls") == ["lxc-attach", "who-web"]
    assert len(asked) == 2


async def test_a_command_that_takes_too_long_is_ended_with_everything_it_started(
    monkeypatch, tmp_path
):
    """Ending only the outer program (`lxc-attach`) left its command running."""
    mark = tmp_path / "still-there"
    later = f"(sleep 1; touch {mark}) & wait"
    monkeypatch.setattr(console, "shell_argv", lambda _t, _c: ["/bin/sh", "-c", later])
    assert (await console.run_shell("host", "x", timeout=0.2))["code"] == 124
    await asyncio.sleep(1.5)
    assert not mark.exists()
