"""restic 0.14, the one of Debian 12, knows neither `--retry-lock` nor
`snapshot:folder` (#925): OpsTend waits for a lock itself."""

import os
import re
import shlex
import shutil
import subprocess

import pytest

from opstend.workloads import offsite

LOCKED = "Fatal: unable to create lock in backend: repository is already locked by PID 7"


class Restic14:
    """Answers as restic 0.14 does; `locked` calls find somebody else's lock."""

    def __init__(self, locked=0, said=LOCKED):
        self.locked, self.said, self.calls = locked, said, []

    def __call__(self, argv, **_):
        self.calls.append(argv)
        if "--retry-lock" in argv:
            return subprocess.CompletedProcess(argv, 1, "", "unknown flag: --retry-lock\n")
        if self.locked:
            self.locked -= 1
            return subprocess.CompletedProcess(argv, 1, "", self.said + "\n")
        return subprocess.CompletedProcess(argv, 0, "[]", "")


@pytest.fixture
def clock(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(offsite, "_clock", lambda: now[0])
    monkeypatch.setattr(offsite, "_sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    return now


def test_an_old_restic_is_found_out_once_and_then_asked_without_the_option(clock):
    host = Restic14()
    restic = offsite.Restic("s3:x", {}, [], run=host)
    restic("snapshots", "--json")
    restic("unlock")
    assert ["--retry-lock" in argv for argv in host.calls] == [True, False, False]
    assert host.calls[1] == ["restic", "--repo", "s3:x", "snapshots", "--json"]


def test_opstend_waits_for_somebody_elses_lock_and_never_removes_it(clock):
    host = Restic14(locked=4)
    offsite.Restic("s3:x", {}, [], run=host)("forget", "--prune")
    assert clock[0] > 0 and [a[3:] for a in host.calls[1:]] == [["forget", "--prune"]] * 5
    assert not [a for a in host.calls if "unlock" in a]


@pytest.mark.parametrize("deadline", [None, 40.0])
def test_the_wait_ends_where_the_option_would_have_ended_it(clock, deadline):
    host = Restic14(locked=10_000)
    restic = offsite.Restic("s3:x", {}, [], run=host, deadline=deadline)
    with pytest.raises(offsite.OffsiteError, match="already locked"):
        restic("snapshots")
    limit = deadline or 30 * 60
    assert limit - 60 <= clock[0] <= limit


def test_any_other_failure_is_not_waited_for(clock):
    host = Restic14(locked=1, said="Fatal: wrong password or no key found")
    with pytest.raises(offsite.OffsiteError, match="wrong password"):
        offsite.Restic("s3:x", {}, [], run=host)("snapshots")
    assert clock[0] == 0 and len(host.calls) == 2


@pytest.mark.parametrize(
    "said",
    [
        "Fatal: unable to open config file: stat /srv/x/config: no such file or directory",
        "Fatal: unable to open config file: Lstat: file does not exist",
    ],
)
def test_an_old_restic_saying_there_is_nothing_yet_gets_a_repository_made(clock, said):
    host = Restic14(locked=1, said=said)
    assert offsite.Restic("s3:x", {}, [], run=host).open_or_create() is True
    assert host.calls[-1][3:] == ["init"]


def as_014(argv, **options):
    """Today's restic underneath, refusing and leaving out what 0.14 does."""
    if "--retry-lock" in argv:
        return subprocess.CompletedProcess(argv, 1, "", "unknown flag: --retry-lock\n")
    assert not [a for a in argv if re.match(r"[0-9a-f]{64}:", a)], "0.14 takes no folder"
    done = subprocess.run(argv, **options)
    if "tag" in argv:
        done.stdout = "modified tags on 1 snapshots\n"
    return done


real = pytest.mark.skipif(shutil.which("restic") is None, reason="restic is not installed")


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """One snapshot of a folder whose name would mean something as a pattern."""
    folder = tmp_path / "site [a]*?" / "data"
    (folder / "sub" / "empty").mkdir(parents=True)
    (folder / "sub" / "file").write_text("content")
    (folder / "sub").chmod(0o750)
    os.utime(folder / "sub" / "file", (1_000_000, 1_000_000))
    os.link(folder / "sub" / "file", folder / "twin")
    (folder / "link").symlink_to("sub/file")
    monkeypatch.setenv("RESTIC_CACHE_DIR", str(tmp_path / "cache"))
    env = {"RESTIC_PASSWORD": "pw", "RESTIC_CACHE_DIR": str(tmp_path / "cache")}
    new = offsite.Restic(str(tmp_path / "repo"), env, [])
    new.open_or_create()
    new("backup", "--host", offsite.HOST_TAG, "--tag", "app=x,backup=1", str(folder))
    old = offsite.Restic(str(tmp_path / "repo"), env, [], run=as_014)
    return new, old, new.snapshots()[0], folder


def tree(root):
    out = {}
    for path in sorted(root.rglob("*")):
        found = path.lstat()
        content = os.readlink(path) if path.is_symlink() else None
        if content is None and path.is_file():
            content = path.read_bytes()
        out[str(path.relative_to(root))] = (
            found.st_mode, found.st_uid, found.st_gid, found.st_mtime_ns, found.st_nlink, content,
        )  # fmt: skip
    return out


@real
def test_an_old_restic_brings_a_folder_back_exactly_as_a_new_one_does(stored, tmp_path):
    new, old, item, folder = stored
    for restic, target in ((new, tmp_path / "new"), (old, tmp_path / "old")):
        target.mkdir(mode=0o700)
        restic.snapshots()
        restic.restore_folder(item["snapshot"], str(folder), target)
    assert tree(tmp_path / "old") == tree(tmp_path / "new")
    assert "sub/empty" in tree(tmp_path / "old")


@real
def test_an_old_restic_says_when_the_folder_is_not_in_the_copy(stored, tmp_path):
    _, old, item, folder = stored
    (tmp_path / "old").mkdir()
    old.snapshots()
    with pytest.raises(offsite.OffsiteError, match="not in the copy"):
        old.restore_folder(item["snapshot"], str(folder.parent / "other"), tmp_path / "old")
    assert list((tmp_path / "old").iterdir()) == []


@real
def test_the_mark_is_followed_when_an_old_restic_does_not_say_the_new_name(stored):
    new, old, item, _ = stored
    marked = offsite._mark_verified(old, item["snapshot"], "app=x")
    after = new.snapshots()
    assert [(s["snapshot"], s["verified"]) for s in after] == [(marked, True)]
    assert marked != item["snapshot"]


def test_the_sftp_connection_is_given_in_the_option_every_restic_knows(tmp_path):
    """restic 0.14 has `sftp.command` but no `sftp.args`."""
    target = {
        "kind": "sftp", "host": "fd00::7", "port": 2222, "user": "backup", "path": "/srv/x",
        "host_key": "ssh-ed25519 " + "A" * 68,
    }  # fmt: skip
    repo, _, options = offsite.repository(target, {"password": "pw"}, tmp_path)
    assert repo == "sftp://backup@[fd00::7]:2222//srv/x" and options[0] == "-o"
    name, command = options[1].split("=", 1)
    words = shlex.split(command)
    assert name == "sftp.command" and words[0] == "ssh" and words[-2:] == ["-s", "sftp"]
    assert words[-7:-2] == ["-p", "2222", "-l", "backup", "fd00::7"]
    assert (
        "StrictHostKeyChecking=yes" in words
        and f"IdentityAgent={tmp_path / offsite.AGENT}" in words
    )
