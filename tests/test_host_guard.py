"""The tests stay away from an OpsTend installed on the same host (#747)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

import host_guard
from opstend.adapters.runner import Runner
from opstend.config import Config, LinuxIntegration


def test_the_default_configuration_points_outside_the_installation():
    config = Config()
    linux = LinuxIntegration(name="a", address="192.0.2.1")
    values = json.dumps([config.model_dump(mode="json"), linux.model_dump(mode="json")])
    for prefix in host_guard.INSTALLATION:
        assert f'"{prefix}' not in values


@pytest.mark.parametrize(
    "access",
    [
        lambda: os.stat("/etc/opstend/secrets/join-token"),
        lambda: open("/var/lib/opstend/state.db"),
        lambda: open("/etc/opstend/opstend.yaml", "w"),
        lambda: os.listdir("/opt/opstend"),
        lambda: os.remove("/var/lib/opstend-backups/copy"),
        lambda: sqlite3.connect("/var/lib/opstend/audit.db"),
    ],
)
def test_an_access_to_the_installation_is_refused_and_noted(access):
    with pytest.raises(FileNotFoundError):
        access()
    assert host_guard.reached
    host_guard.reached.clear()  # expected here; otherwise the test would fail for it


def test_a_test_of_a_real_host_may_open_up_one_folder(monkeypatch):
    monkeypatch.setattr(host_guard, "allowed", ("/var/lib/opstend/builds/ci1",))
    os.path.exists("/var/lib/opstend/builds/ci1/context")
    assert not host_guard.reached
    os.path.exists("/var/lib/opstend/builds/ci10")
    assert host_guard.reached
    host_guard.reached.clear()


def test_asking_whether_a_file_is_there_is_noted_too():
    assert not Path("/run/opstend/agent.sock").exists()
    assert host_guard.reached
    host_guard.reached.clear()


@pytest.mark.parametrize(
    "argv",
    [
        ["sudo", "-n", "true"],
        ["podman", "ps"],
        ["/usr/bin/systemctl", "restart", "x"],
        ["pct", "list"],
        ["qm", "list"],
        ["nft", "list", "ruleset"],
        ["/opt/opstend/current/bin/opstend", "lxc-guest"],
    ],
)
def test_a_program_of_the_machine_is_not_started(argv):
    with pytest.raises(FileNotFoundError, match="the tests do not start"):
        subprocess.run(argv, check=False)
    assert host_guard.reached
    host_guard.reached.clear()  # expected here; otherwise the test would fail for it


async def test_the_real_runner_is_held_too():
    with pytest.raises(FileNotFoundError, match="the tests do not start"):
        await Runner().run(["/opt/opstend/current/bin/opstend", "lxc-guest"], input_data=b"{}")
    host_guard.reached.clear()


def test_a_program_a_test_wrote_itself_is_started(tmp_path):
    fake = tmp_path / "podman"
    fake.write_text("#!/bin/sh\necho fake\n")
    fake.chmod(0o755)
    by_name = ["podman"]  # looked up in PATH, as the runner does
    done = subprocess.run(by_name, env={"PATH": str(tmp_path)}, capture_output=True, check=True)
    assert done.stdout == b"fake\n"
    assert not host_guard.reached


def test_a_link_to_the_real_one_is_not_a_program_of_the_test(tmp_path):
    (tmp_path / "podman").symlink_to("/usr/bin/podman")
    with pytest.raises(FileNotFoundError, match="the tests do not start"):
        subprocess.run([str(tmp_path / "podman")], check=False)
    host_guard.reached.clear()


def test_other_programs_start_as_before():
    plain = ["true"]
    subprocess.run(plain, check=True)
    assert not host_guard.reached
