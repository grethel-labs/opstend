"""A host gets the commands OpsTend needs before an application starts.

Regression (live test, openSUSE Leap 15.6 from the minimal cloud image): `nft` was not
installed. Deploying an application failed at "Close the new networks off ...", whose
fallback install ran `zypper --non-interactive nftables` (without `install`), with a
traceback cut off at 300 characters.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from opstend.workloads import hostprep, isolation, prep_diagnostics
from opstend.workloads.hostprep import PackageFailure, PackagePreparationError


class Host:
    """A host with one package manager; `has` holds the commands it has."""

    def __init__(self, monkeypatch, manager: str | None, has=("podman",), fails=False) -> None:
        self.has = {*has, *([manager] if manager else [])}
        self.ran: list[list[str]] = []
        self.fails = fails
        monkeypatch.setattr(hostprep.shutil, "which", self.which)
        monkeypatch.setattr(isolation.shutil, "which", self.which)
        monkeypatch.setattr(hostprep, "_run", self.run)

    def which(self, command: str) -> str | None:
        return f"/usr/sbin/{command}" if command in self.has else None

    def run(self, argv: list[str]) -> None:
        self.ran.append(argv)
        if self.fails and "nftables" in argv:
            raise subprocess.CalledProcessError(104, argv, b"", b"not found in repositories")
        if "nftables" in argv:
            self.has.add("nft")


@pytest.mark.parametrize(
    ("distribution", "manager", "commands"),
    [
        ("opensuse", "zypper", [["zypper", "--non-interactive", "install", "nftables"]]),
        ("alpine", "apk", [["apk", "add", "--no-cache", "nftables"]]),
        (
            "debian",
            "apt-get",
            [
                ["apt-get", "update", "-q"],
                ["apt-get", "install", "-y", "--no-install-recommends", "nftables"],
            ],
        ),
        ("fedora", "dnf", [["dnf", "install", "-y", "nftables"]]),
        ("arch", "pacman", [["pacman", "-S", "--noconfirm", "--needed", "nftables"]]),
    ],
)
def test_a_host_without_nft_gets_it_with_its_package_manager(
    monkeypatch, distribution, manager, commands
):
    host = Host(monkeypatch, manager)
    assert hostprep.ensure_tools() == "nftables installed", distribution
    assert host.ran == commands
    # The next time nothing is installed.
    host.ran.clear()
    assert hostprep.ensure_tools() == "nft present" and host.ran == []


def test_preparing_a_host_installs_the_tools_before_anything_starts(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(hostprep.os, "geteuid", lambda: 0)
    for name in ("ensure_podman", "ensure_tools", "ensure_user", "ensure_confinement",
                 "ensure_nested_confinement", "ensure_restart"):  # fmt: skip
        monkeypatch.setattr(hostprep, name, lambda name=name: calls.append(name) or name)
    monkeypatch.setattr(hostprep, "ensure_range", lambda path: "range")
    hostprep.prepare()
    assert calls[:2] == ["ensure_podman", "ensure_tools"]


@pytest.mark.parametrize("manager", ["zypper", None])
def test_a_host_that_cannot_install_nft_says_so_in_plain_words(monkeypatch, manager):
    Host(monkeypatch, manager, fails=True)
    with pytest.raises(PackagePreparationError) as failed:
        hostprep.ensure_tools()
    assert failed.value.failure == PackageFailure.FIREWALL
    said = prep_diagnostics.message(failed.value.failure, "leap-1")
    assert "leap-1" in said and "nft" in said and "nftables" in said
    assert "Traceback" not in said


def test_a_package_that_does_not_bring_the_command_is_no_success(monkeypatch):
    host = Host(monkeypatch, "zypper")
    monkeypatch.setattr(host, "run", lambda argv: host.ran.append(argv))
    monkeypatch.setattr(hostprep, "_run", host.run)
    with pytest.raises(PackagePreparationError) as failed:
        hostprep.ensure_tools()
    assert failed.value.failure == PackageFailure.FIREWALL


def test_the_firewall_installs_nft_the_same_way(monkeypatch, tmp_path):
    from opstend.entry import hostside
    from opstend.vpn import system

    host = Host(monkeypatch, "zypper")
    loaded: list[str] = []

    def run(argv, **kw):
        if argv[:3] == ["podman", "network", "ls"]:
            network = {"name": "opstend-wl-a", "network_interface": "podman1",
                       "labels": {"opstend.workload": "a"}}  # fmt: skip
            return subprocess.CompletedProcess(argv, 0, json.dumps([network]), "")
        assert argv == ["nft", "-f", "-"] and "nft" in host.has, argv
        loaded.append(kw["input"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(isolation.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation.subprocess, "run", run)
    monkeypatch.setattr(isolation, "LOCK", tmp_path / "isolation.lock")
    monkeypatch.setattr(hostside, "stored", lambda: hostside.HostRules())
    monkeypatch.setattr(hostside, "stored_uses", lambda: hostside.HostRules())
    monkeypatch.setattr(system, "_service", lambda enable: None)
    assert "isolated" in isolation.apply()
    assert host.ran == [["zypper", "--non-interactive", "install", "nftables"]] and loaded


def test_isolate_says_what_is_missing_without_a_traceback(monkeypatch, capsys):
    from opstend import cli

    def missing() -> str:
        raise PackagePreparationError(PackageFailure.FIREWALL)

    monkeypatch.setattr(isolation, "apply", missing)
    assert cli.main(["isolate"]) == PackageFailure.FIREWALL
    err = capsys.readouterr().err
    assert "nftables" in err and "Traceback" not in err

    def refused() -> str:
        raise subprocess.CalledProcessError(1, ["nft", "-f", "-"], "", "Error: syntax error\n")

    monkeypatch.setattr(isolation, "apply", refused)
    assert cli.main(["isolate"]) == 1
    assert capsys.readouterr().err.strip() == "nft: Error: syntax error"


async def test_the_deployment_step_names_the_missing_command():
    from opstend.adapters.runner import Result
    from opstend.workloads import manager
    from opstend.workloads.plan import OPSTEND, Command

    class Runner:
        async def run(self, argv, **kw):
            code = PackageFailure.FIREWALL if argv == [OPSTEND, "isolate"] else 0
            return Result(argv, code, "", "Container preparation failed ...")

    plan = [Command([OPSTEND, "isolate"], "Close the new networks off", check=True)]
    with pytest.raises(RuntimeError) as failed:
        await manager.execute(plan, Runner(), None, host_name="leap-1")  # type: ignore[arg-type]
    said = str(failed.value)
    assert said.startswith("Container preparation on leap-1 failed.") and "nftables" in said
