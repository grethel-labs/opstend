"""Which updates a machine installs by itself, chosen per machine."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.adapters.linux import Linux
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.models import Host, Update
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.updates import host_mode


def host(name, manager):
    return Host(id=f"linux:{name}", name=name, platform="linux", address="10.0.0.1",
                tags=[f"pkg={manager}"])  # fmt: skip


@pytest.mark.parametrize(
    ("manager", "expected"),
    [("apt", "security"), ("dnf", "security"), ("apk", "all"), ("zypper", "all"),
     ("pacman", "manual"), ("", "manual")],
)  # fmt: skip
def test_by_default_each_distribution_gets_what_suits_it(manager, expected):
    assert host_mode.effective(Store(), host("a", manager)) == expected


def test_a_choice_per_machine_wins_and_security_needs_a_distribution_that_marks_it():
    store = Store()
    store.put(host_mode.KIND, "linux:a", {"id": "linux:a", "updates": "manual"})
    assert host_mode.effective(store, host("a", "apk")) == "manual"
    store.put(host_mode.KIND, "linux:a", {"id": "linux:a", "updates": "security"})
    assert host_mode.effective(store, host("a", "apk")) == "manual"  # it cannot tell
    assert host_mode.effective(store, host("a", "apt")) == "security"


def proposals(modes, updates):
    engine = type("E", (), {"list": lambda *a, **k: []})()
    reconciler = Reconciler(Governor(Policy()), engine)
    obs = Observations(updates=updates, update_modes=modes)
    return {p.target: p for p in reconciler.propose(obs) if p.key.startswith("patch:")}


def update(target, security):
    return Update(id=f"{target}:x", target=target, kind="package", current="1",
                  available="2", security=security)  # fmt: skip


def test_the_machine_s_mode_decides_what_is_proposed():
    found = proposals(
        {"linux:alpine": "all", "linux:debian": "security", "linux:arch": "manual"},
        [update("linux:alpine", False), update("linux:debian", False),
         update("linux:debian", True), update("linux:arch", True)],
    )  # fmt: skip
    assert set(found) == {"linux:alpine", "linux:debian"}
    assert found["linux:alpine"].steps[0].params == {
        "host": "linux:alpine",
        "security_only": False,
        "way_back": "",
    }
    assert found["linux:debian"].steps[0].params["security_only"] is True
    assert found["linux:alpine"].category == "patch"  # it runs in the maintenance window


class Machine:
    ssh = None

    def __init__(self):
        self.ran = []

    async def run(self, argv, **_):
        self.ran.append(argv)
        out = ""
        if argv[:3] == ["apt-get", "-s", "-q"]:
            out = (
                "Inst libssl3 [3.0.1] (3.0.2 Debian-Security:13/stable-security [amd64])\n"
                "Inst vim [9.0] (9.1 Debian:13/stable [amd64])\n"
            )
        return Result(argv, 0, out, "")


def test_on_debian_only_security_updates_are_installed():
    """Found while building this: "security only" upgraded everything on apt."""
    machine = Machine()
    linux = Linux("linux:a", "127.0.0.1", machine)
    linux.facts.manager = "apt"
    asyncio.run(linux.upgrade(security_only=True))
    installed = machine.ran[-1]
    assert installed[-3:] == ["install", "--only-upgrade", "libssl3"]
    assert [
        "apt-get",
        "-y",
        "-q",
        "-o",
        "Dpkg::Options::=--force-confold",
        "upgrade",
    ] not in machine.ran


def test_a_distribution_without_security_marks_refuses_security_only():
    linux = Linux("linux:a", "127.0.0.1", Machine())
    linux.facts.manager = "apk"
    with pytest.raises(Exception, match="security"):
        asyncio.run(linux.upgrade(security_only=True))


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


def test_the_app_shows_and_changes_the_mode(client):
    linux = next(h for h in client.get("/api/hosts").json() if h["platform"] == "linux")
    path = f"/api/hosts/{linux['id']}"
    shown = client.get(path).json()["update_mode"]
    assert shown["chosen"] == "auto" and shown["why"]
    changed = client.put(f"{path}/update-mode", json={"updates": "manual"})
    assert changed.status_code == 200 and changed.json()["effective"] == "manual"
    assert client.get(path).json()["update_mode"]["chosen"] == "manual"
    assert client.put(f"{path}/update-mode", json={"updates": "often"}).status_code == 422
    proxmox = next(h for h in client.get("/api/hosts").json() if h["platform"] == "proxmox")
    assert client.get(f"/api/hosts/{proxmox['id']}").json()["update_mode"] is None
    assert (
        client.put(f"/api/hosts/{proxmox['id']}/update-mode", json={"updates": "all"}).status_code
        == 404
    )
