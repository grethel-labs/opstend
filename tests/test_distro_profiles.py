"""AppArmor profiles a distribution ships too narrow for its own tools (issue #373)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from opstend import distro_profiles
from opstend.distro_profiles import COMPLETIONS, complete_profiles

# Ubuntu 26.04's profile for uutils `who` (apparmor 5.0.2-0ubuntu1~26.04.1), shortened:
# no rule for the user database, and the extension point every shipped profile has.
UBUNTU_2604_WHO = """abi <abi/5.0>,
include <tunables/global>

profile who @{coreutil_dirs}who {
  include <abstractions/base>
  include <abstractions/wutmp>
  /dev/pts/ r,
  @{coreutil_dirs}who mr,
  /run/systemd/sessions/@{int} r,
  capability kill,
  audit deny /var/** w,
  audit deny @{run}/utmp w,

  include if exists <local/who>
}
"""


@pytest.fixture
def apparmor(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "apparmor.d"
    (root / "local").mkdir(parents=True)
    (root / "abstractions").mkdir()
    (root / "abstractions" / "nameservice-strict").write_text("@{etc_ro}/passwd r,\n")
    (root / "who").write_text(UBUNTU_2604_WHO)
    enabled = tmp_path / "enabled"
    enabled.write_text("Y\n")
    return {"root": root, "enabled": enabled}


class Loader:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.fail = fail

    def __call__(self, argv: list[str]) -> None:
        self.calls.append(argv)
        if self.fail:
            raise subprocess.CalledProcessError(1, argv, stderr=b"syntax error")


def run(apparmor: dict[str, Path], load: Loader) -> list[str]:
    return complete_profiles(apparmor["root"], apparmor["enabled"], load)


def test_who_may_read_the_user_database_on_ubuntu_2604(apparmor):
    load = Loader()
    said = run(apparmor, load)

    local = (apparmor["root"] / "local" / "who").read_text()
    assert "include <abstractions/nameservice-strict>" in local
    assert local.startswith("# Added by OpsTend")
    assert load.calls == [["apparmor_parser", "--replace", str(apparmor["root"] / "who")]]
    assert said == ["AppArmor profile who completed"]
    assert (apparmor["root"] / "local" / "who").stat().st_mode & 0o777 == 0o600
    # The profile itself is the distribution's and stays as it was.
    assert (apparmor["root"] / "who").read_text() == UBUNTU_2604_WHO


def test_nothing_happens_the_second_time(apparmor):
    run(apparmor, Loader())
    before = (apparmor["root"] / "local" / "who").stat().st_mtime_ns
    load = Loader()
    assert run(apparmor, load) == []
    assert load.calls == []
    assert (apparmor["root"] / "local" / "who").stat().st_mtime_ns == before


def test_the_administrators_own_additions_stay(apparmor):
    own = "# mine\n/srv/wtmp r,\n"
    (apparmor["root"] / "local" / "who").write_text(own)
    (apparmor["root"] / "local" / "who").chmod(0o640)
    run(apparmor, Loader())
    local = (apparmor["root"] / "local" / "who").read_text()
    assert local.startswith(own)
    assert (apparmor["root"] / "local" / "who").stat().st_mode & 0o777 == 0o640
    assert "include <abstractions/nameservice-strict>" in local


def test_a_profile_that_already_reads_the_user_database_is_left_alone(apparmor):
    fixed = UBUNTU_2604_WHO.replace(
        "  include <abstractions/wutmp>\n",
        "  include <abstractions/wutmp>\n  include <abstractions/nameservice-strict>\n",
    )
    (apparmor["root"] / "who").write_text(fixed)
    load = Loader()
    assert run(apparmor, load) == []
    assert load.calls == []
    assert not (apparmor["root"] / "local" / "who").exists()


@pytest.mark.parametrize("why", ["no profile", "apparmor off", "no extension point", "no rules"])
def test_hosts_without_the_gap_are_left_alone(apparmor, why):
    if why == "no profile":
        (apparmor["root"] / "who").unlink()
    elif why == "apparmor off":
        apparmor["enabled"].write_text("N\n")
    elif why == "no extension point":
        (apparmor["root"] / "who").write_text(
            UBUNTU_2604_WHO.replace("  include if exists <local/who>\n", "")
        )
    else:
        (apparmor["root"] / "abstractions" / "nameservice-strict").unlink()
    load = Loader()
    assert run(apparmor, load) == []
    assert load.calls == []
    assert not (apparmor["root"] / "local" / "who").exists()


def test_a_refused_addition_is_taken_back(apparmor):
    own = "# mine\n"
    (apparmor["root"] / "local" / "who").write_text(own)
    said = run(apparmor, Loader(fail=True))
    assert (apparmor["root"] / "local" / "who").read_text() == own
    assert said == ["AppArmor profile who left as it was: the parser refused the addition"]


def test_a_refused_addition_leaves_no_file_behind(apparmor):
    run(apparmor, Loader(fail=True))
    assert not (apparmor["root"] / "local" / "who").exists()


def test_a_link_in_place_of_the_local_file_is_not_followed(apparmor, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("keep\n")
    (apparmor["root"] / "local" / "who").symlink_to(target)
    load = Loader()
    said = run(apparmor, load)
    assert target.read_text() == "keep\n"
    assert load.calls == []
    assert said == ["AppArmor profile who left as it was: its local file is not a plain file"]


def test_only_read_rules_are_added():
    """A completion lets a tool read what it needs; it never grants capabilities,
    network access, writes or execution."""
    for completion in COMPLETIONS:
        assert completion.rules.strip().startswith("include <abstractions/")
        assert "capability" not in completion.rules
        assert "network" not in completion.rules


def test_the_parser_is_called_without_a_shell(monkeypatch):
    seen: list[object] = []

    def fake_run(argv, **kwargs):
        seen.append((argv, kwargs.get("shell", False)))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(
        distro_profiles.shutil, "which", lambda name, path=None: f"/usr/sbin/{name}"
    )
    monkeypatch.setattr(distro_profiles.subprocess, "run", fake_run)
    distro_profiles._load(["apparmor_parser", "--replace", "/etc/apparmor.d/who"])
    assert seen == [(["/usr/sbin/apparmor_parser", "--replace", "/etc/apparmor.d/who"], False)]
