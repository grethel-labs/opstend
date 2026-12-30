"""A damaged repository on the keeping host is set aside, never removed, and a fresh one
takes the newest backup whole (#1128)."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from opstend.workloads import backup_store, offsite, transfer
from test_backup_store import NEWER, OLDER, VOLUME, root, write_backup  # noqa: F401

pytestmark = pytest.mark.skipif(shutil.which("restic") is None, reason="needs restic")

PASSWORD = "test-only"
THIRD = "cccccccccccc"


def ask(op: str, backup: str = "", run=subprocess.run, **more):
    body = {"op": op, "workload": "notes", "password": PASSWORD, **more}
    if backup:
        body["backup"] = backup
    return backup_store.handle(body, run)


def folder() -> Path:
    return Path(transfer.workload_directory("notes"))


def aside() -> list[Path]:
    return sorted(folder().glob(f"{transfer.REPOSITORY}-damaged-*"))


def made(backup: str, content: bytes, run=subprocess.run) -> dict:
    begun = ask("begin", backup, run)
    previous = transfer.sent_manifest(VOLUME, begun["base"]) if begun["base"] else None
    write_backup(backup, {backup: content}, previous)
    return ask("commit", backup, run, volumes=[VOLUME])


def lose_the_newest_data(before: set[Path]) -> None:
    new = [p for p in (folder() / transfer.REPOSITORY / "data").rglob("*") if p.is_file()]
    max(set(new) - before, key=lambda p: p.stat().st_size).unlink()


def packs() -> set[Path]:
    return {p for p in (folder() / transfer.REPOSITORY / "data").rglob("*") if p.is_file()}


def readable(backup: str) -> bytes:
    ask("open", backup)
    found = Path(transfer.backup_source("notes", backup)) / VOLUME
    data = b"".join(p.read_bytes() for p in found.iterdir() if p.is_file())
    ask("close", backup)
    return data


def damaged_once(root) -> tuple[bytes, bytes]:  # noqa: F811
    """A first whole backup, a second one, then the second one's data is lost."""
    one, two = os.urandom(200_000), os.urandom(900_000)
    made(OLDER, one)
    before = packs()
    made(NEWER, two)
    lose_the_newest_data(before)
    return one, two


def test_the_next_backup_sets_the_damaged_repository_aside_and_is_whole(root):  # noqa: F811
    _one, two = damaged_once(root)

    begun = ask("begin", THIRD)
    write_backup(THIRD, {NEWER: two}, transfer.sent_manifest(VOLUME, begun["base"]))
    done = ask("commit", THIRD, volumes=[VOLUME])

    [old] = aside()
    assert done["set_aside"]["name"] == old.name and done["set_aside"]["bytes"] > 0
    assert done["set_aside"]["backups"] == sorted([OLDER, NEWER])
    assert (old / "config").is_file(), "set aside as it is"
    assert readable(THIRD) == two
    env = {"RESTIC_PASSWORD": PASSWORD, "RESTIC_CACHE_DIR": str(root / "cache")}
    fresh = offsite.Restic(str(folder() / transfer.REPOSITORY), env, [])
    fresh("check")


def test_an_older_backup_is_still_read_from_the_repository_set_aside(root):  # noqa: F811
    one, _two = damaged_once(root)
    made(THIRD, os.urandom(1000))

    assert readable(OLDER) == one


def test_a_second_damage_soon_after_sets_nothing_aside_and_says_why(root):  # noqa: F811
    damaged_once(root)
    before = packs()
    made(THIRD, os.urandom(500_000))
    lose_the_newest_data(before)  # in the fresh repository
    kept = aside()

    with pytest.raises(backup_store.StoreError, match="disk"):
        made("dddddddddddd", os.urandom(1000))

    assert aside() == kept


def test_without_room_for_a_whole_backup_nothing_is_moved(root, monkeypatch):  # noqa: F811
    damaged_once(root)
    monkeypatch.setattr(backup_store, "_free", lambda _folder: 1000)

    with pytest.raises(backup_store.StoreError, match="room"):
        made(THIRD, os.urandom(1000))

    assert not aside() and (folder() / transfer.REPOSITORY / "config").is_file()


def cut_off_at(command: str, nth: int = 1):
    """restic that dies at the nth call of `command`."""
    seen = [0]

    def run(argv, **kwargs):
        if command in argv:
            seen[0] += 1
            if seen[0] == nth:
                raise OSError("the machine went away")
        return subprocess.run(argv, **kwargs)

    return run


@pytest.mark.parametrize(("command", "nth"), [("init", 1), ("backup", 2), ("check", 2)])
def test_cut_off_at_any_step_the_next_backup_is_whole_and_the_old_one_is_kept(
    root,  # noqa: F811
    command: str,
    nth: int,
):
    one, _two = damaged_once(root)
    with contextlib.suppress(OSError, backup_store.StoreError):  # a check is asked again
        made(THIRD, os.urandom(1000), cut_off_at(command, nth))
    new = os.urandom(2000)

    made("dddddddddddd", new)

    assert len(aside()) == 1
    assert readable("dddddddddddd") == new and readable(OLDER) == one


def test_a_half_made_repository_is_cleared_away_one_that_lost_its_config_is_kept(
    root,  # noqa: F811
):
    made(OLDER, os.urandom(1000))
    (folder() / transfer.REPOSITORY / "config").unlink()

    made(NEWER, os.urandom(1000))

    [old] = aside()
    assert list((old / "snapshots").iterdir()), "it held backups: kept"


def test_the_survey_says_what_is_set_aside_here(root):  # noqa: F811
    damaged_once(root)
    made(THIRD, b"c")

    said = ask("survey", known=[OLDER, NEWER, THIRD])["aside"]

    assert [a["name"] for a in said] == [p.name for p in aside()]
    assert said[0]["backups"] == sorted([OLDER, NEWER]) and said[0]["bytes"] > 0


def test_only_a_person_removes_what_is_only_in_the_repository_set_aside(root):  # noqa: F811
    damaged_once(root)
    made(THIRD, os.urandom(1000))

    kept = ask("delete", OLDER, rule=True)
    assert kept == {"deleted": False, "forgotten": 0, "aside": True}
    assert readable(OLDER)

    assert ask("delete", OLDER)["forgotten"] == 1
    with pytest.raises(backup_store.StoreError, match="not on this machine"):
        ask("open", OLDER)


def test_the_repository_set_aside_goes_as_a_whole_when_a_person_says(root):  # noqa: F811
    damaged_once(root)
    made(THIRD, os.urandom(1000))
    [old] = aside()

    assert ask("drop_aside", name=old.name) == {"removed": True}

    assert not aside() and readable(THIRD)
    for wrong in (transfer.REPOSITORY, "../notes", "x"):
        with pytest.raises(backup_store.StoreError):
            ask("drop_aside", name=wrong)


def test_many_missing_files_are_still_said_to_be_gone_data(root):  # noqa: F811
    """restic names what is gone in its first lines and ends with a count: the end that is
    passed on says nothing of it."""
    before = packs()
    ask("begin", OLDER)
    write_backup(OLDER, {f"file-{i}": os.urandom(200_000) for i in range(8)})
    ask("commit", OLDER, volumes=[VOLUME])
    older = packs() - before
    made(NEWER, b"b")
    max(older, key=lambda p: p.stat().st_size).unlink()

    with pytest.raises(backup_store.StoreError) as failed:
        ask("open", OLDER)

    words = str(failed.value)
    assert words.startswith("data-gone: ") and "<data/" in words, "what is missing is named"
    assert "There were" in words and "lchown" not in words, "not what only followed"


def test_gone_data_of_a_repository_set_aside_is_said_to_be_there(root):  # noqa: F811
    before = packs()
    made(OLDER, os.urandom(900_000))
    older = packs() - before
    before = packs()
    made(NEWER, os.urandom(900_000))
    max(older, key=lambda p: p.stat().st_size).unlink()
    made(THIRD, b"c")  # sets the damaged repository aside

    with pytest.raises(backup_store.StoreError, match=r"^data-gone-aside: "):
        ask("open", OLDER)


def test_deleting_what_was_set_aside_does_not_forget_that_the_disk_was_damaged(root, monkeypatch):  # noqa: F811
    damaged_once(root)
    made(THIRD, b"c")
    ask("drop_aside", name=aside()[0].name)
    before = packs()
    made(OLDER[::-1], os.urandom(900_000))
    lose_the_newest_data(before)

    with pytest.raises(backup_store.StoreError, match="damaged-again"):
        made(NEWER[::-1], b"e")
    assert aside() == []

    later = time.time() + backup_store.ASIDE_AGAIN + 60
    monkeypatch.setattr(backup_store.time, "time", lambda: later)
    made(THIRD[::-1], b"f")
    assert len(aside()) == 1, "a month on it may be another matter"


@pytest.mark.parametrize("left", ["data/ab/abcd", "index/abcd", "snapshots/abcd"])
@pytest.mark.parametrize("by", ["backup", "survey"])
def test_nothing_that_could_still_be_recovered_is_removed(root, left: str, by: str):  # noqa: F811
    """Without its configuration and snapshots, `restic recover` may still find data."""
    repository = folder() / transfer.REPOSITORY
    (repository / left).parent.mkdir(parents=True)
    (repository / left).write_bytes(b"kept")

    if by == "backup":
        made(OLDER, b"a")
    else:
        said = ask("survey", known=[])["aside"]
        assert [a["name"] for a in said] == [p.name for p in aside()], "the leader learns of it"

    [kept] = aside()
    assert (kept / left).read_bytes() == b"kept"
    assert (folder() / backup_store.LAST_ASIDE).is_file()


@pytest.mark.parametrize("by", ["backup", "survey"])
def test_what_an_interrupted_start_left_is_cleared_away(root, by: str):  # noqa: F811
    repository = folder() / transfer.REPOSITORY
    (repository / "data" / "ab").mkdir(parents=True)
    (repository / "keys").mkdir()
    (repository / "keys" / "abcd").write_bytes(b"key")

    if by == "backup":
        made(OLDER, b"a")
    else:
        ask("survey", known=[])

    assert aside() == [] and not (folder() / backup_store.LAST_ASIDE).exists()
    assert not (repository / "keys" / "abcd").exists()


def test_a_backup_that_is_only_in_a_repository_set_aside_is_not_gone(root):  # noqa: F811
    _one, two = damaged_once(root)
    begun = ask("begin", THIRD)
    write_backup(THIRD, {NEWER: two}, transfer.sent_manifest(VOLUME, begun["base"]))
    ask("commit", THIRD, volumes=[VOLUME])
    assert aside()

    assert ask("has", OLDER) == {"held": True}
    assert ask("has", "dddddddddddd") == {"held": False}
    shutil.rmtree(folder() / transfer.REPOSITORY)
    assert ask("has", OLDER) == {"held": True}, "with no repository of today beside it"
    config = aside()[0] / "config"
    config.unlink()
    config.write_bytes(b"not a repository any more")
    assert ask("has", OLDER) == {"held": False}, "one that cannot be read holds nothing"


def test_a_repository_so_damaged_that_the_backup_itself_fails_is_set_aside_too(root):  # noqa: F811
    """Without the listings of the last backup restic ends as if a file of the source
    could not be read. That was said, and every backup after failed the same way."""
    made(OLDER, os.urandom(200_000))
    for pack in packs():
        pack.unlink()
    content = os.urandom(1000)

    done = made(NEWER, content)

    [old] = aside()
    assert done["set_aside"]["name"] == old.name
    assert readable(NEWER) == content


def snapshots_of(backup: str) -> list[dict]:
    env = {"RESTIC_PASSWORD": PASSWORD}
    found = []
    for path in [folder() / transfer.REPOSITORY, *aside()]:
        restic = offsite.Restic(str(path), env, ["--no-cache"])
        args = ("snapshots", "--json", "--tag", f"backup={backup}")
        found += json.loads(restic(*args).stdout or "[]") or []
    return found


def with_an_unreadable_file(backup: str, run=subprocess.run) -> None:
    """A backup one of whose files really cannot be read when it is stored."""
    ask("begin", backup, run)
    write_backup(backup, {backup: b"x" * 1000, "closed": b"y" * 1000}, None)
    closed = folder() / transfer.MIRROR / VOLUME / "closed"
    closed.chmod(0)
    try:
        ask("commit", backup, run, volumes=[VOLUME])
    finally:
        closed.chmod(0o600)


def test_a_file_that_cannot_be_read_is_still_said_and_nothing_is_set_aside(root):  # noqa: F811
    made(OLDER, os.urandom(1000))

    with pytest.raises(backup_store.StoreError, match=r"could not be read$"):
        with_an_unreadable_file(NEWER)

    assert not aside()
    assert snapshots_of(NEWER) == [], "what was stored of it must never count as a backup"


def test_an_incomplete_snapshot_that_cannot_be_removed_is_said(root):  # noqa: F811
    made(OLDER, os.urandom(1000))

    def removes_nothing(argv, **kw):
        if "forget" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.run(argv, **kw)

    with pytest.raises(backup_store.StoreError, match="stayed in the repository"):
        with_an_unreadable_file(NEWER, removes_nothing)


def test_after_a_backup_that_failed_on_a_damaged_repository_no_part_of_it_stays(root):  # noqa: F811
    made(OLDER, os.urandom(200_000))
    for pack in packs():
        pack.unlink()

    made(NEWER, os.urandom(1000))

    assert len(snapshots_of(NEWER)) == 1, "the whole one, in the fresh repository"


def test_a_check_that_cannot_be_made_sets_nothing_aside_and_is_said(root):  # noqa: F811
    made(OLDER, os.urandom(200_000))
    for pack in packs():
        pack.unlink()

    def no_check(argv, **kwargs):
        if "check" in argv:
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.run(argv, **kwargs)

    with pytest.raises(backup_store.StoreError, match="could not be checked"):
        made(NEWER, os.urandom(1000), no_check)

    assert not aside()
    assert snapshots_of(NEWER) == []


def test_a_person_who_checked_the_disk_lets_a_fresh_repository_start(root):  # noqa: F811
    damaged_once(root)
    made(THIRD, b"c")
    before = packs()
    made(OLDER[::-1], os.urandom(900_000))
    lose_the_newest_data(before)
    with pytest.raises(backup_store.StoreError, match="damaged-again"):
        made(NEWER[::-1], b"e")

    assert ask("disk_checked") == {"ok": True}
    made(THIRD[::-1], b"f")

    assert len(aside()) == 2, "the damaged one is kept, not removed"


def test_the_damage_the_check_was_about_does_not_count_against_the_disk(root, monkeypatch):  # noqa: F811
    """After the check, what was damaged before it is set aside; damage found later is the
    first one of the checked disk, the one after that the second."""
    later = [0]
    real = backup_store.time.time
    monkeypatch.setattr(backup_store.time, "time", lambda: real() + later[0])

    def backup_and_lose(backup: str) -> None:
        later[0] += 5
        before = packs()
        made(backup, os.urandom(900_000))
        lose_the_newest_data(before)

    damaged_once(root)
    later[0] += 5
    made(THIRD, b"c")  # sets the first damaged one aside
    backup_and_lose("111111111111")
    with pytest.raises(backup_store.StoreError, match="damaged-again"):
        made("222222222222", b"e")

    later[0] += 5
    ask("disk_checked")
    later[0] += 5
    made("333333333333", b"f")  # the damage the check was about
    assert len(aside()) == 2

    backup_and_lose("444444444444")
    later[0] += 5
    made("555555555555", b"g")  # damaged again after the check: the first time
    assert len(aside()) == 3

    backup_and_lose("666666666666")
    later[0] += 5
    with pytest.raises(backup_store.StoreError, match="damaged-again"):
        made("777777777777", b"h")
    assert len(aside()) == 3
