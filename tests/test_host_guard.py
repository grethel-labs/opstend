"""The tests stay away from an OpsTend installed on the same host (#747)."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

import pytest

import host_guard
from opstend.config import Config, LinuxIntegration
from opstend.runtime import Runtime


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


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
@pytest.mark.parametrize("closed", ["the folder", "the file"])
async def test_a_join_code_we_may_not_read_is_not_there(tmp_path, caplog, closed):
    """Both places that look at the join code: building the runtime, and its start."""
    folder = tmp_path / "secrets"
    folder.mkdir()
    code = folder / "join-token"
    code.write_text("code")
    locked = folder if closed == "the folder" else code
    locked.chmod(0)
    config = Config.model_validate(
        {
            "data_dir": str(tmp_path / "data"),
            "listen": {"cluster": "127.0.0.1:0"},
            "cluster": {"join_token_file": str(code)},
        }
    )
    said = "may not look at the join code"
    try:
        with caplog.at_level(logging.INFO, "opstend"):
            rt = Runtime(config)
            assert caplog.text.count(said) == 1
            try:
                await rt._cluster_setup()
            finally:
                await rt.stop()
    finally:
        locked.chmod(0o700)
    assert caplog.text.count(said) == 2
    assert "created a new cluster" in caplog.text  # as without a code
