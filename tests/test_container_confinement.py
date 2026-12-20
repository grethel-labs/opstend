"""Containers keep OpsTend's AppArmor profile and may still open sockets.

Regression (live test, Ubuntu 24.04, kernel 6.8, Podman 4.9.3): containers start with
no-new-privileges, so the kernel stacks the runtime's profile `crun` from the apparmor
package with OpsTend's `opstend-containers`. Written for ABI 4.0, that stack refused every
inet and inet6 socket (`apparmor="DENIED" operation="create" class="net" profile="crun"`):
whoami died with "listen tcp :80: socket: permission denied" and its forwarder restarted
thousands of times. Written without an ABI, the same stack allows them. On Debian 13 with
a 7.0 kernel only ABI 4.0 lets containers use local sockets (#289). So prepare-containers
tries the profile under the label containers get, and keeps the first one that works.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from opstend.workloads import hostprep, prep_diagnostics
from opstend.workloads.hostprep import PackageFailure, PackagePreparationError


class Kernel:
    """What the host's kernel allows: `refuses` holds (ABI 4.0 named?, label) pairs under
    which a process may not open sockets; `unknown` labels cannot be checked."""

    def __init__(self, apparmor, refuses=(), unknown=()) -> None:
        self.apparmor, self.refuses, self.unknown = apparmor, set(refuses), set(unknown)
        self.loaded: list[str] = []
        self.probed: list[tuple[bool, str]] = []

    def load(self, argv: list[str]) -> None:
        assert argv[:2] == ["apparmor_parser", "--replace"]
        self.loaded.append(open(argv[2]).read())

    def probe(self, label: str) -> bool | None:
        abi = "abi <abi/4.0>," in self.loaded[-1]
        self.probed.append((abi, label))
        if label in self.unknown:
            return None
        return (abi, label) not in self.refuses


def host(tmp_path, *, abi: bool = True, runtimes=("crun",)):
    apparmor, enabled = tmp_path / "apparmor.d", tmp_path / "enabled"
    (apparmor / "abi").mkdir(parents=True)
    enabled.write_text("Y\n")
    if abi:
        (apparmor / "abi" / "4.0").write_text("")
    for runtime in runtimes:
        (apparmor / runtime).write_text(f"profile {runtime} flags=(unconfined) {{}}")
    return apparmor, enabled, tmp_path / "containers.conf.d" / "50.conf", tmp_path / "modules"


CRUN = "crun//&opstend-containers"
RUNC = "runc//&opstend-containers"


@pytest.mark.parametrize(
    ("distribution", "abi", "runtimes", "refuses", "written_with_abi"),
    [
        # Ubuntu 24.04 (kernel 6.8): the stack with crun refuses sockets under ABI 4.0.
        ("ubuntu-24.04", True, ("crun",), {(True, CRUN)}, False),
        # Ubuntu 26.04 (kernel 7.0) and Debian 13 (also with Proxmox VE's 7.0 kernel).
        ("ubuntu-26.04", True, ("crun",), set(), True),
        ("debian-13", True, ("crun", "runc"), set(), True),
        # A host whose runc stack refuses them under ABI 4.0, crun's does not.
        ("runc-only", True, ("crun", "runc"), {(True, RUNC)}, False),
        # AppArmor 3 (openSUSE Leap 15.6, Debian 12): no ABI 4.0, one profile only.
        ("apparmor-3", False, ("runc",), set(), False),
    ],
)
def test_the_profile_is_the_first_under_which_containers_may_open_sockets(
    tmp_path, distribution, abi, runtimes, refuses, written_with_abi
):
    apparmor, enabled, config, _ = host(tmp_path, abi=abi, runtimes=runtimes)
    kernel = Kernel(apparmor, refuses)
    said = hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    profile = (apparmor / "opstend-containers").read_text()
    assert ("abi <abi/4.0>," in profile) is written_with_abi, distribution
    assert kernel.loaded[-1] == profile
    # Each runtime with a profile of its own is stacked with OpsTend's.
    assert {label for _, label in kernel.probed} == {f"{r}//&opstend-containers" for r in runtimes}
    assert 'apparmor_profile = "opstend-containers"' in config.read_text()
    if abi and not written_with_abi:
        assert "without ABI 4.0" in said
        # The profile without an ABI is the same profile otherwise (as before #289).
        assert profile.endswith(hostprep.apparmor_profile(abi=False))
    # Containers keep their confinement: nothing is switched off.
    assert "deny mount," in profile and "network," in profile


def test_the_profile_that_worked_last_time_is_tried_first_until_the_kernel_changes(
    tmp_path, monkeypatch
):
    """Each refused attempt leaves a denial in the kernel log; prepare-containers runs
    before every deployment."""
    monkeypatch.setattr(hostprep, "kernel_release", lambda: "6.8.0-147-generic")
    apparmor, enabled, config, _ = host(tmp_path)
    kernel = Kernel(apparmor, {(True, CRUN)})
    hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert kernel.probed == [(True, CRUN), (False, CRUN)]
    kernel.probed.clear()
    said = hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert kernel.probed == [(False, CRUN)] and "present without ABI 4.0" in said
    assert "under kernel 6.8.0-147-generic" in (apparmor / "opstend-containers").read_text()
    # Another kernel: ABI 4.0 is tried again first.
    monkeypatch.setattr(hostprep, "kernel_release", lambda: "6.8.0-155-generic")
    kernel.refuses = set()
    kernel.probed.clear()
    hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert kernel.probed == [(True, CRUN)]
    assert "abi <abi/4.0>," in (apparmor / "opstend-containers").read_text()
    # A kernel under which the one written last stops working: the other one.
    kernel.refuses = {(True, CRUN)}
    kernel.probed.clear()
    hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    kernel.refuses = {(False, CRUN)}
    kernel.probed.clear()
    hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert kernel.probed == [(False, CRUN), (True, CRUN)]


def test_without_a_runtime_profile_the_label_is_opstends_alone(tmp_path):
    apparmor, enabled, config, _ = host(tmp_path, runtimes=())
    (apparmor / "runc").write_text("")  # a runtime profile is what makes a host affected
    kernel = Kernel(apparmor)
    hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert [label for _, label in kernel.probed] == [RUNC]


def test_a_check_that_cannot_run_keeps_the_preferred_profile(tmp_path):
    apparmor, enabled, config, _ = host(tmp_path)
    kernel = Kernel(apparmor, unknown={CRUN})
    assert "installed" in hostprep.ensure_confinement(
        apparmor, enabled, config, kernel.load, kernel.probe
    )
    assert "abi <abi/4.0>," in (apparmor / "opstend-containers").read_text()
    assert len(kernel.loaded) == 1


def test_a_host_that_refuses_sockets_under_every_profile_starts_nothing(tmp_path):
    """A container that may not open its socket died and restarted thousands of times.
    Now preparation fails before any container starts, and says why once."""
    apparmor, enabled, config, _ = host(tmp_path)
    kernel = Kernel(apparmor, {(True, CRUN), (False, CRUN)})
    with pytest.raises(PackagePreparationError) as refused:
        hostprep.ensure_confinement(apparmor, enabled, config, kernel.load, kernel.probe)
    assert refused.value.failure == PackageFailure.SOCKETS_REFUSED
    # AppArmor stays on, and OpsTend's profile stays loaded.
    assert (apparmor / "opstend-containers").exists() and kernel.loaded
    said = prep_diagnostics.message(PackageFailure.SOCKETS_REFUSED, "web-1")
    assert "AppArmor on this host refuses network sockets for containers" in said
    assert "web-1" in said and "nothing was started" in said


def test_the_cli_carries_the_refusal_as_its_exit_status(monkeypatch, capsys):
    from opstend import cli

    def refuses() -> list[str]:
        raise PackagePreparationError(PackageFailure.SOCKETS_REFUSED)

    monkeypatch.setattr(hostprep, "prepare", refuses)
    assert cli.main(["prepare-containers"]) == PackageFailure.SOCKETS_REFUSED
    assert "refuses network sockets" in capsys.readouterr().err


def test_nested_containers_get_the_profile_that_works_too(tmp_path):
    apparmor, enabled, _, modules = host(tmp_path)
    nested = "crun//&opstend-nested"
    kernel = Kernel(apparmor, {(True, nested)})
    said = hostprep.ensure_nested_confinement(apparmor, enabled, modules, kernel.load, kernel.probe)
    assert "present" in said
    assert (apparmor / "opstend-nested").read_text().endswith(hostprep.nested_profile(abi=False))
    assert [label for _, label in kernel.probed] == [nested, nested]
    # Under every profile refused: the module still names it (other parts are not held
    # up), and the preparation says so.
    kernel = Kernel(apparmor, {(True, nested), (False, nested)})
    said = hostprep.ensure_nested_confinement(apparmor, enabled, modules, kernel.load, kernel.probe)
    assert "refuses network sockets" in said


def test_the_check_runs_a_process_under_the_label_and_opens_sockets():
    # Without the label (no AppArmor here, or no such profile) the check cannot run.
    assert hostprep.sockets_allowed("opstend-no-such-profile-for-tests") is None
    # The part that runs under the label opens inet, inet6 and local sockets.
    done = subprocess.run([sys.executable, "-I", "-S", "-c", hostprep.SOCKET_PROBE], check=False)
    assert done.returncode == 0
    refused = hostprep.SOCKET_PROBE.replace(
        "import socket, sys\n",
        "import socket, sys\n"
        "socket.socketpair = lambda: (_ for _ in ()).throw(PermissionError(13, 'denied'))\n",
        1,
    )
    done = subprocess.run([sys.executable, "-I", "-S", "-c", refused], check=False)
    assert done.returncode == hostprep.REFUSED
