"""The host's part of a restore without a safety backup (#1187): the data about to be
overwritten is copied into a volume of its own first."""

import io
import json
import os
import subprocess
import time

import pytest

from opstend.agent import check
from opstend.agent_rules import OWN_COMMAND
from opstend.workloads import transfer, volume_aside, volume_owner
from opstend.workloads.volume_owner import Maps

APP = "notes"
SOURCE = "opstend-notes-db"
TARGET = "opstend-aside-0123456789ab"


@pytest.fixture
def host(tmp_path, monkeypatch):
    """Volumes as folders, with the labels Podman would keep."""
    labels: dict[str, str] = {}
    (tmp_path / SOURCE).mkdir()

    def podman(*args):
        name = args[-1]
        if args[:2] == ("volume", "create"):
            (tmp_path / name).mkdir()
            for at, arg in enumerate(args):
                if arg == "--label":
                    key, _, value = args[at + 1].partition("=")
                    labels[name if key == "opstend.aside" else "ids:" + name] = value
        elif args[:2] == ("volume", "rm"):
            for folder, dirs, files in os.walk(tmp_path / name, topdown=False):
                for f in files + dirs:
                    path = os.path.join(folder, f)
                    os.rmdir(path) if os.path.isdir(path) and not os.path.islink(
                        path
                    ) else os.remove(path)
            os.rmdir(tmp_path / name)
            labels.pop(name, None)
        elif args[0] == "info":  # where new volumes are made
            return f"{tmp_path}\n"
        elif args[:2] == ("volume", "ls"):
            return "".join(
                f"{p.name}\t{labels.get(p.name, '')}\t{labels.get('ids:' + p.name, '')}\n"
                for p in tmp_path.iterdir()
            )
        return ""

    monkeypatch.setattr(volume_aside, "podman", podman)
    monkeypatch.setattr(volume_aside, "RECORDS", tmp_path.parent / f"{tmp_path.name}-records")
    monkeypatch.setattr(volume_aside, "_range", lambda _name, _records: None)
    monkeypatch.setattr(volume_aside, "_created", lambda _name: "")
    monkeypatch.setattr(transfer, "volume_path", lambda name, **_kw: str(tmp_path / name))
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    return tmp_path, labels


def test_the_copy_keeps_rights_times_links_and_extended_attributes(host):
    root, labels = host
    source = root / SOURCE
    (source / "sub").mkdir()
    (source / "sub" / "a").write_text("old data")
    os.chmod(source / "sub" / "a", 0o600)
    os.chmod(source, 0o700)
    os.setxattr(source, "user.top", b"too")
    with open(source / "holes", "wb") as sparse:
        sparse.truncate(64 * 1024 * 1024)
    os.setxattr(source / "sub" / "a", "user.note", b"kept")
    os.link(source / "sub" / "a", source / "second")
    (source / "out").symlink_to("/etc/hostname")
    # What takes room: the file once however often it is linked, holes not at all.
    assert volume_aside.copy(SOURCE, TARGET, APP)["bytes"] < 1024 * 1024
    copy = root / TARGET
    assert labels[TARGET] == APP
    assert (copy / "sub" / "a").read_text() == "old data"
    assert os.stat(copy / "sub" / "a").st_mode & 0o777 == 0o600
    assert os.stat(copy).st_mode & 0o777 == 0o700
    assert os.getxattr(copy / "sub" / "a", "user.note") == b"kept"
    assert os.getxattr(copy, "user.top") == b"too"
    assert os.stat(copy / "holes").st_size == 64 * 1024 * 1024
    assert os.stat(copy / "holes").st_blocks * 512 < 1024 * 1024
    assert os.stat(copy / "second").st_ino == os.stat(copy / "sub" / "a").st_ino
    assert os.readlink(copy / "out") == "/etc/hostname"
    for name in ("sub/a", "second"):
        was, now = os.stat(source / name), os.stat(copy / name)
        assert (was.st_uid, was.st_gid, was.st_mtime_ns) == (
            now.st_uid,
            now.st_gid,
            now.st_mtime_ns,
        )


def test_a_copy_that_breaks_off_leaves_nothing_behind(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")

    def broken(source, target):
        (root / TARGET / "half").write_text("x")
        raise OSError("No space left on device")

    monkeypatch.setattr(volume_aside, "_copy_files", broken)
    with pytest.raises(OSError):
        volume_aside.copy(SOURCE, TARGET, APP)
    assert not (root / TARGET).exists() and (root / SOURCE / "a").read_text() == "old data"


def test_too_little_room_makes_no_volume(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 10**18)
    found = volume_aside.room([SOURCE])
    assert found["bytes"] >= 8 and found["free"] - found["bytes"] < found["keep"]
    with pytest.raises(ValueError, match="not enough free space"):
        volume_aside.copy(SOURCE, TARGET, APP)
    assert not (root / TARGET).exists()


def test_the_copy_stops_when_the_reserve_is_reached_while_it_runs(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")
    looked = []

    def free(_info):  # there is room when the copy begins; then something else fills the disk
        looked.append(1)
        return (10**12 if len(looked) == 1 else 0), 1

    monkeypatch.setattr(transfer, "_free_and_reserve", free)
    monkeypatch.setattr(volume_aside, "CP", ["sh", "-c", "sleep 60", "cp"])
    monkeypatch.setattr(volume_aside, "LOOK_EVERY", 0.01)
    began = time.monotonic()
    with pytest.raises(ValueError, match="not enough free space"):
        volume_aside.copy(SOURCE, TARGET, APP)
    assert time.monotonic() - began < 30 and not (root / TARGET).exists()
    assert (root / SOURCE / "a").read_text() == "old data"


def test_only_a_volume_opstend_set_aside_is_removed(host):
    root, _ = host
    (root / TARGET).mkdir()  # the name alone is not enough
    with pytest.raises(ValueError, match="not set aside"):
        volume_aside.remove(TARGET)
    with pytest.raises(ValueError):
        volume_aside.remove(SOURCE)
    assert (root / TARGET).exists() and (root / SOURCE).exists()
    (root / TARGET).rmdir()
    volume_aside.copy(SOURCE, TARGET, APP)
    volume_aside.remove(TARGET)
    assert not (root / TARGET).exists()
    volume_aside.remove(TARGET)  # gone already: nothing to do


def test_the_copy_remembers_the_range_its_files_follow(host, monkeypatch):
    _root, labels = host
    was = Maps([(0, 200000, 1024)], [(0, 300000, 1024)])
    monkeypatch.setattr(volume_aside, "_range", lambda _name, _records: was)
    volume_aside.copy(SOURCE, TARGET, APP)
    assert volume_aside.range_of(labels["ids:" + TARGET]) == was


def test_a_closed_folder_is_copied_as_it_was_before_it_was_closed(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")
    records = volume_owner.Records(root / "records")
    v = volume_owner.Volume(SOURCE, str(root / SOURCE), "")
    before = {"uid": os.getuid(), "gid": os.getgid(), "mode": 0o700, "xattrs": {}}
    records.keep_closed(v, before)
    monkeypatch.setattr(volume_aside, "RECORDS", records.folder)
    os.chmod(root / SOURCE, 0o500)  # stands for the closed folder
    volume_aside.copy(SOURCE, TARGET, APP)
    assert os.stat(root / TARGET).st_mode & 0o777 == 0o700


def test_data_halfway_to_another_range_is_not_copied(host, monkeypatch):
    root, _ = host
    records = volume_owner.Records(root / "records")
    v = volume_owner.Volume(SOURCE, str(root / SOURCE), "")
    was = Maps([(0, 200000, 1024)], [(0, 200000, 1024)])
    records.start_move(v, was, {})
    monkeypatch.setattr(volume_aside, "RECORDS", records.folder)
    with pytest.raises(ValueError, match="halfway"):
        volume_aside.copy(SOURCE, TARGET, APP)
    assert not (root / TARGET).exists()


def test_a_copy_a_container_uses_stays_and_says_so(host, monkeypatch):
    root, _ = host
    volume_aside.copy(SOURCE, TARGET, APP)
    podman = volume_aside.podman

    def busy(*args):
        if args[:2] == ("volume", "rm"):
            raise subprocess.CalledProcessError(2, args, stderr="volume is being used by 1a2b")
        return podman(*args)

    monkeypatch.setattr(volume_aside, "podman", busy)
    with pytest.raises(ValueError, match="in use"):
        volume_aside.remove(TARGET)
    assert (root / TARGET).exists()


def test_putting_back_replaces_the_data_and_moves_it_to_the_container_s_range(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")
    was = Maps([(0, 200000, 1024)], [(0, 200000, 1024)])
    now = Maps([(0, 400000, 1024)], [(0, 400000, 1024)])
    monkeypatch.setattr(volume_aside, "_range", lambda _name, _records: was)
    volume_aside.copy(SOURCE, TARGET, APP)
    (root / SOURCE / "a").write_text("restored")
    (root / SOURCE / "newer").mkdir()
    (root / SOURCE / "newer" / "b").write_text("x")
    monkeypatch.setattr(volume_aside, "RECORDS", root / "records")
    monkeypatch.setattr(volume_aside, "_container", lambda _volume, _app: ("x-db", now, False))
    moved = []

    def follow(v, new, records, disk, in_use, by=""):
        moved.append((v.name, records.owner(v), new))

    monkeypatch.setattr(volume_owner, "follow", follow)
    volume_aside.put_back([(TARGET, SOURCE)])
    assert (root / SOURCE / "a").read_text() == "old data"
    assert not (root / SOURCE / "newer").exists()
    assert moved == [(SOURCE, was, now)]
    assert (root / TARGET / "a").read_text() == "old data"  # the copy stays


def test_nothing_is_put_back_under_a_running_application(host, monkeypatch):
    root, _ = host
    (root / SOURCE / "a").write_text("old data")
    volume_aside.copy(SOURCE, TARGET, APP)
    (root / SOURCE / "a").write_text("restored")
    maps = Maps([(0, 1, 1)], [(0, 1, 1)])
    monkeypatch.setattr(volume_aside, "_container", lambda _volume, _app: ("x-db", maps, True))
    with pytest.raises(ValueError, match="Stop the application"):
        volume_aside.put_back([(TARGET, SOURCE)])
    with pytest.raises(ValueError, match="another application"):
        volume_aside.put_back([(TARGET, "opstend-other-db")])
    assert (root / SOURCE / "a").read_text() == "restored"


def test_the_agent_takes_the_command_without_arguments_only():
    check([OWN_COMMAND, "volume-aside"])
    for argv in ([OWN_COMMAND, "volume-aside", "x"], [OWN_COMMAND, "volume-aside-back", "a", "b"],
                 [OWN_COMMAND, "volume-aside-back"]):  # a person's command alone  # fmt: skip
        with pytest.raises(PermissionError):
            check(argv)


def test_the_command_replaces_only_when_told_to(host, monkeypatch, capsys):
    done = []
    monkeypatch.setattr(volume_aside, "put_back", lambda pairs: done.append(pairs[0][1]))
    assert volume_aside.cli_back(TARGET, SOURCE) == 1 and done == []
    said = capsys.readouterr().err
    assert "replaces what" in said and "is not kept" in said and "--replace" in said
    assert volume_aside.cli_back(TARGET, SOURCE, replace=True) == 0 and done == [SOURCE]


def disks(monkeypatch, root, *, source, volumes):
    """The source volume on a data disk of its own, apart from the one new volumes go to."""
    monkeypatch.setattr(
        volume_aside,
        "_free",
        lambda folder: (source if folder == str(root / SOURCE) else volumes, 1000),
    )


def test_a_full_disk_for_new_volumes_counts_and_not_the_one_of_the_data(host, monkeypatch):
    root, _labels = host
    (root / SOURCE / "a").write_text("old data")
    disks(monkeypatch, root, source=10**12, volumes=500)
    found = volume_aside.room([SOURCE])
    assert (found["free"], found["keep"], found["where"]) == (500, 1000, str(root))
    with pytest.raises(volume_aside.Refused) as refused:
        volume_aside.copy(SOURCE, TARGET, APP)
    assert refused.value.said["reason"] == "full"
    assert not (root / TARGET).exists()


def test_a_full_data_disk_is_no_reason_to_keep_no_copy(host, monkeypatch):
    root, _labels = host
    (root / SOURCE / "a").write_text("old data")
    disks(monkeypatch, root, source=0, volumes=10**12)
    assert volume_aside.room([SOURCE])["free"] == 10**12
    volume_aside.copy(SOURCE, TARGET, APP)
    assert (root / TARGET / "a").read_text() == "old data"


def asked(monkeypatch, **request):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request) + "\n"))
    return volume_aside.cli()


OTHER, SECOND = "opstend-notes-files", "opstend-aside-abcdefabcdef"


def restored(host, monkeypatch, *, running=False):
    """Two volumes with their copies, holding what a restore wrote since."""
    root, _ = host
    (root / OTHER).mkdir()
    for volume, copy in ((SOURCE, TARGET), (OTHER, SECOND)):
        (root / volume / "a").write_text("old data")
        volume_aside.copy(volume, copy, APP)
        (root / volume / "a").write_text("restored")
    monkeypatch.setattr(volume_aside, "_container", lambda _v, _app: ("", None, running))
    pairs = [{"copy": TARGET, "volume": SOURCE}, {"copy": SECOND, "volume": OTHER}]
    return root, {"op": "back", "application": APP, "pairs": pairs, "keep": False, "check": False}


def held(root):
    return [(root / v / "a").read_text() for v in (SOURCE, OTHER)]


def test_the_job_puts_copies_back_only_into_their_own_application(host, monkeypatch, capsys):
    root, request = restored(host, monkeypatch)
    assert asked(monkeypatch, **(request | {"application": "other"})) == 1
    assert "another application" in capsys.readouterr().err
    assert held(root) == ["restored", "restored"]
    assert asked(monkeypatch, **request) == 0
    assert held(root) == ["old data", "old data"]


def test_a_look_beforehand_changes_nothing_under_a_running_application(host, monkeypatch, capsys):
    root, request = restored(host, monkeypatch, running=True)
    assert asked(monkeypatch, **(request | {"check": True})) == 0
    assert json.loads(capsys.readouterr().out) == {"why": ""}
    assert held(root) == ["restored", "restored"]


@pytest.mark.parametrize("check", [True, False])
def test_one_copy_missing_leaves_every_volume_as_it_is(host, monkeypatch, capsys, check):
    root, request = restored(host, monkeypatch)
    volume_aside.remove(SECOND)
    assert asked(monkeypatch, **(request | {"check": check})) == 1
    said = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert said["reason"] == "untouched" and SECOND in said["error"]
    assert held(root) == ["restored", "restored"]


def test_what_is_kept_first_counts_with_what_is_put_back(host, monkeypatch, capsys):
    root, request = restored(host, monkeypatch)
    for volume in (SOURCE, OTHER):
        (root / volume / "a").write_bytes(b"x" * 8192)
    monkeypatch.setattr(volume_aside, "_free", lambda _f: (12_000, 1_000))
    # Without keeping, putting the small copies back frees room; with it, 16 KiB do not fit.
    assert asked(monkeypatch, **(request | {"check": True, "keep": True})) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["why"] == "room" and found["bytes"] >= 8192 and found["free"] == 12_000
    assert asked(monkeypatch, **(request | {"check": True})) == 0
    assert json.loads(capsys.readouterr().out) == {"why": ""}


def test_after_the_first_file_is_gone_it_is_not_called_untouched(host, monkeypatch, capsys):
    _root, request = restored(host, monkeypatch)

    def broken(_source, _target):
        raise OSError("the disk broke")

    monkeypatch.setattr(volume_aside, "_copy_files", broken)
    assert asked(monkeypatch, **request) == 1
    said = capsys.readouterr().err
    assert "the disk broke" in said and "untouched" not in said
