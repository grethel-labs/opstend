"""The host's part of a restore without a safety backup (#1187): the data about to be
overwritten is copied into a volume of its own first."""

import os
import time

import pytest

from opstend.workloads import transfer, volume_aside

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
            labels[name] = args[3].split("=", 1)[1]
        elif args[:2] == ("volume", "rm"):
            for folder, dirs, files in os.walk(tmp_path / name, topdown=False):
                for f in files + dirs:
                    path = os.path.join(folder, f)
                    os.rmdir(path) if os.path.isdir(path) and not os.path.islink(
                        path
                    ) else os.remove(path)
            os.rmdir(tmp_path / name)
            labels.pop(name, None)
        elif args[:2] == ("volume", "ls"):
            return "".join(f"{p.name}\t{labels.get(p.name, '')}\n" for p in tmp_path.iterdir())
        return ""

    monkeypatch.setattr(volume_aside, "podman", podman)
    monkeypatch.setattr(transfer, "volume_path", lambda name, **_kw: str(tmp_path / name))
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    return tmp_path, labels


def test_the_copy_keeps_rights_times_links_and_extended_attributes(host):
    root, labels = host
    source = root / SOURCE
    (source / "sub").mkdir()
    (source / "sub" / "a").write_text("old data")
    os.chmod(source / "sub" / "a", 0o640)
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
    assert os.stat(copy / "sub" / "a").st_mode & 0o777 == 0o640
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
