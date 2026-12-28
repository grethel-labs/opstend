"""Containers enter without the host's path profiles (#845).

Live (Ubuntu 26.04, kernel 7.0, Podman 5.7): with no-new-privileges the kernel stacks the
profile of whoever starts a container with the container's own. Ubuntu's profile of
`/usr/bin/crun` is in unconfined mode, and with such a part in the label the profiles the
host attaches by path (mosquitto, ghostscript, ...) applied inside containers. Entered
under an enforced profile that allows everything, they do not. OpsTend has Podman run a
small wrapper as `crun` that does that for its containers only.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from opstend.workloads import hostprep

FAKE_CRUN = """#!/bin/sh
printf 'crun'; for a in "$@"; do printf ' [%s]' "$a"; done; echo
if [ -n "$FD" ] && [ -e "/proc/self/fd/$FD" ]; then echo open; fi
exit 23
"""


class Wrapper:
    def __init__(self, tmp_path: Path, *, uid: int | None = None) -> None:
        self.dir = tmp_path
        self.crun = tmp_path / "crun"
        self.crun.write_text(FAKE_CRUN)
        self.crun.chmod(0o755)
        # Stands for the kernel's file; a missing folder for a profile that is not loaded.
        self.onexec = tmp_path / "attr" / "exec"
        self.onexec.parent.mkdir()
        for name in ("opstend-containers", "opstend-nested"):
            (tmp_path / name).write_text("  signal (receive) peer=opstend-runtime,\n")
        self.path = tmp_path / "opstend-crun"
        self.path.write_text(
            hostprep.runtime_wrapper(
                self.crun,
                self.onexec,
                os.getuid() if uid is None else uid,
                tmp_path,
            )
        )
        self.path.chmod(0o755)

    def bundle(self, profile: object, **more: object) -> str:
        directory = self.dir / "bundle"
        directory.mkdir(exist_ok=True)
        process = {"apparmorProfile": profile, **more}
        (directory / "config.json").write_text(json.dumps({"process": process}))
        return str(directory)

    def run(self, *args: str, **kwargs: object) -> tuple[list[str], int]:
        self.onexec.unlink(missing_ok=True)
        done = subprocess.run(
            [str(self.path), *args], capture_output=True, text=True, check=False, **kwargs
        )
        assert done.stderr == ""
        return done.stdout.splitlines(), done.returncode

    @property
    def entered(self) -> bool:
        """Whether the last run asked the kernel for the entry profile."""
        if not self.onexec.exists():
            return False
        assert self.onexec.read_text() == "exec opstend-runtime"
        return True


def plain(*args: str) -> list[str]:
    return ["crun" + "".join(f" [{a}]" for a in args)]


@pytest.mark.parametrize("profile", ["opstend-containers", "opstend-nested"])
def test_a_container_of_opstend_is_started_and_entered_under_the_entry_profile(tmp_path, profile):
    wrapper = Wrapper(tmp_path)
    bundle = wrapper.bundle(profile)
    process = tmp_path / "process.json"
    process.write_text(json.dumps({"apparmorProfile": profile}))
    for args in (
        ("--root", "/r", "create", "--bundle", bundle, "id"),
        ("create", "-b", bundle, "id"),
        ("run", f"--bundle={bundle}", "id"),
        ("exec", "--process", str(process), "id"),
        ("exec", f"--process={process}", "id"),
    ):
        lines, code = wrapper.run(*args)
        # crun gets the arguments as they were given, and its exit status is the answer.
        assert lines == plain(*args) and wrapper.entered
        assert code == 23


@pytest.mark.parametrize(
    "profile", [None, "unconfined", "containers-default-0.62.2", "opstend-containers-x"]
)
def test_every_other_container_is_crun_as_before(tmp_path, profile):
    wrapper = Wrapper(tmp_path)
    # A value that only looks like ours, in the environment, says nothing.
    bundle = wrapper.bundle(profile, env=['X={"apparmorProfile": "opstend-containers"}'])
    lines, code = wrapper.run("create", "--bundle", bundle, "a b")
    assert lines == plain("create", "--bundle", bundle, "a b") and not wrapper.entered
    assert code == 23


def test_in_doubt_crun_runs_as_before(tmp_path):
    wrapper = Wrapper(tmp_path)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "config.json").write_text("{")
    listed = tmp_path / "list.json"
    listed.write_text("[]")
    for args in (
        ("--version",),
        ("kill", "id", "15"),
        ("create", "--bundle"),
        ("create", "--bundle", str(broken), "id"),
        ("create", "--bundle", str(tmp_path / "gone"), "id"),
        ("exec", "--process", str(listed), "id"),
    ):
        lines, code = wrapper.run(*args)
        assert lines == plain(*args) and not wrapper.entered
        assert code == 23
    # The entry profile not loaded (early after a boot): the kernel refuses it, the
    # container starts all the same.
    bundle = wrapper.bundle("opstend-containers")
    wrapper.onexec.parent.rmdir()
    assert wrapper.run("create", "-b", bundle) == (plain("create", "-b", bundle), 23)


def test_another_user_than_root_gets_crun_as_before(tmp_path):
    wrapper = Wrapper(tmp_path, uid=os.getuid() + 1)
    bundle = wrapper.bundle("opstend-containers")
    assert wrapper.run("create", "-b", bundle)[0] == plain("create", "-b", bundle)
    assert not wrapper.entered


def test_after_a_return_to_an_earlier_opstend_containers_start_as_it_expects(tmp_path):
    wrapper = Wrapper(tmp_path)
    bundle = wrapper.bundle("opstend-containers")
    # What an earlier release writes over the profile knows nothing of the entry.
    (tmp_path / "opstend-containers").write_text(hostprep.apparmor_profile())
    wrapper.run("create", "-b", bundle)
    assert not wrapper.entered
    (tmp_path / "opstend-containers").write_text(hostprep.apparmor_profile(entered=True))
    wrapper.run("create", "-b", bundle)
    assert wrapper.entered


def test_open_files_reach_crun(tmp_path):
    wrapper = Wrapper(tmp_path)
    bundle = wrapper.bundle("opstend-containers")
    with open(os.devnull) as handle:
        high = fcntl.fcntl(handle.fileno(), fcntl.F_DUPFD, 100)  # nobody else's number
    try:
        lines, _ = wrapper.run("create", "-b", bundle, pass_fds=(high,), env={"FD": str(high)})
    finally:
        os.close(high)
    assert lines[-1] == "open"


class Host:
    """An Ubuntu with its own profile of crun; `refuses` holds labels without sockets."""

    def __init__(self, tmp_path: Path, refuses: tuple[str, ...] = ()) -> None:
        self.apparmor, self.enabled = tmp_path / "apparmor.d", tmp_path / "enabled"
        (self.apparmor / "abi").mkdir(parents=True)
        for abi in ("4.0", "5.0"):
            (self.apparmor / "abi" / abi).write_text("")
        (self.apparmor / "opstend-containers").write_text("")
        self.enabled.write_text("Y\n")
        self.wrapper = tmp_path / "libexec" / "opstend-crun"
        self.config = tmp_path / "containers.conf.d" / "51-opstend-runtime.conf"
        self.refuses, self.probed = refuses, []
        self.admin: Path | None = None

    def ensure(self, wanted: bool = True) -> str:
        def probe(label: str) -> bool:
            self.probed.append(label)
            return label not in self.refuses

        return hostprep.ensure_runtime_entry(
            self.apparmor,
            self.enabled,
            self.wrapper,
            self.config,
            load=lambda argv: None,
            probe=probe,
            wanted=lambda _: wanted,
            others=lambda: self.admin,
        )


def test_the_wrapper_is_named_before_crun_so_that_podman_never_depends_on_it(tmp_path):
    host = Host(tmp_path)
    assert host.ensure() == "containers start without the host's path profiles"
    assert tomllib.loads(host.config.read_text()) == {
        "engine": {"runtimes": {"crun": [str(host.wrapper), "/usr/bin/crun"]}}
    }
    assert host.wrapper.stat().st_mode & 0o777 == 0o755
    assert host.wrapper.parent.stat().st_mode & 0o777 == 0o755
    profile = (host.apparmor / "opstend-runtime").read_text()
    assert "profile opstend-runtime flags=" in profile and "unconfined" not in profile
    assert host.probed == ["opstend-containers//&opstend-runtime"]
    assert host.ensure() == "containers start without the host's path profiles"


@pytest.mark.parametrize("why", ["not needed", "admin's own crun", "no sockets", "no AppArmor"])
def test_where_it_is_not_needed_or_not_safe_crun_stays_and_the_wrapper_goes(tmp_path, why):
    host = Host(tmp_path)
    host.ensure()
    if why == "admin's own crun":
        host.admin = Path("/etc/containers/containers.conf")
    elif why == "no sockets":
        host.refuses = ("opstend-containers//&opstend-runtime",)
    elif why == "no AppArmor":
        host.enabled.write_text("N\n")
    said = host.ensure(wanted=why != "not needed")
    assert said != "containers start without the host's path profiles"
    assert not host.config.exists()
    assert not host.wrapper.exists()


def test_the_entry_is_wanted_only_where_the_distribution_confines_crun_by_path(tmp_path):
    apparmor = tmp_path / "apparmor.d"
    (apparmor / "abi").mkdir(parents=True)
    crun = tmp_path / "there"
    crun.write_text("")
    (apparmor / "crun").write_text("")
    # Debian 13 and Ubuntu 24.04 ship a crun profile, but no AppArmor 5.
    (apparmor / "abi" / "4.0").write_text("")
    assert not hostprep.entry_wanted(apparmor, crun)
    (apparmor / "abi" / "5.0").write_text("")
    assert hostprep.entry_wanted(apparmor, crun)
    assert not hostprep.entry_wanted(apparmor, tmp_path / "gone")
    # ... and without the entry their profile is, byte for byte, what it was.
    assert "opstend-runtime" not in hostprep.apparmor_profile()
    assert "opstend-runtime" not in hostprep.nested_profile(abi=False)


def test_the_container_profiles_cover_the_label_of_an_entered_container():
    for text, name in (
        (hostprep.apparmor_profile(entered=True), "opstend-containers"),
        (hostprep.nested_profile(entered=True), "opstend-nested"),
    ):
        assert f"{name}//&opstend-runtime" in text
        assert "signal (receive) peer=opstend-runtime," in text


def test_somebody_elses_crun_setting_is_found(tmp_path):
    ours, theirs = tmp_path / "51-opstend-runtime.conf", tmp_path / "containers.conf"
    ours.write_text('[engine.runtimes]\ncrun = ["/x"]\n')
    theirs.write_text('[engine]\nruntime = "crun"\n[engine.runtimes]\nrunsc = ["/r"]\n')
    assert hostprep.own_crun_setting([theirs, ours, tmp_path / "gone"], ours) is None
    theirs.write_text('[engine.runtimes]\ncrun = ["/opt/crun"]\n')
    assert hostprep.own_crun_setting([theirs, ours], ours) == theirs
    theirs.write_text("[engine\n")
    assert hostprep.own_crun_setting([theirs, ours], ours) == theirs
