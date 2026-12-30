"""A plain setting with several lines (a certificate) reaches the program of a Proxmox
container: the configuration of a container holds one line per value, so such a value goes
in as a file through the small starter, like a secret does."""

from __future__ import annotations

from pathlib import Path

import pytest

from opstend.deploy.spec import EnvVar
from opstend.workloads.backends import proxmox_lxc
from test_backend_proxmox_lxc import GOOD, HOST, store_with, workload
from test_lxc_guest import Host, deploy, unit

PEM = "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def folder(host: Host) -> Path:
    return host.tmp / "state" / "secrets" / "app" / "app-server" / "env"


def test_a_value_with_several_lines_goes_in_as_a_file(host: Host):
    deploy(host, unit(env={"CERT": PEM, "PORT": "8444"}, secret_env={}))
    conf = host.conf(9700)
    assert "PORT=8444" in conf
    assert "BEGIN CERTIFICATE" not in conf
    assert "entrypoint: /.opstend/starter /.opstend/env -- advisories serve" in conf
    # The starter takes one newline off again.
    assert (folder(host) / "CERT").read_text() == PEM + "\n"
    assert not (folder(host) / "PORT").exists()


def test_it_stands_beside_the_secrets(host: Host):
    deploy(host, unit(env={"CERT": PEM}))
    assert sorted(f.name for f in folder(host).iterdir()) == ["ADVISORIES_INITIAL_KEY", "CERT"]


@pytest.mark.parametrize("value", ["a\x00b", "x\n" + "y" * 70000])
def test_what_the_starter_cannot_carry_is_refused(value: str):
    with pytest.raises(ValueError, match="not an environment variable"):
        unit(env={"CERT": value})


def test_the_application_is_said_to_need_the_starter_for_such_a_setting():
    w = workload()
    w.secrets = {}
    for service in w.services:
        service.env = [e for e in service.env if not e.secret]
    assert not proxmox_lxc.needs_starter(w)
    w.services[0].env.append(EnvVar(name="CERT", value=PEM))
    assert proxmox_lxc.needs_starter(w)
    probe = GOOD | {"starter": False}
    reasons = proxmox_lxc.unavailable_reasons(w, HOST, store_with(probe))
    assert any("several lines" in str(r) for r in reasons)
    assert not any("A secret of this application" in str(r) for r in reasons)


def test_the_application_is_said_to_need_the_starter_for_such_a_command():
    w = workload()
    w.secrets = {}
    w.services[0].command = ["app", "it's"]
    assert proxmox_lxc.needs_starter(w)
    reasons = proxmox_lxc.unavailable_reasons(w, HOST, store_with(GOOD | {"starter": False}))
    assert any("A command of this application" in str(r) for r in reasons)
