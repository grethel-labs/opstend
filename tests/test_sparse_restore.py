"""A backup unpacked from the repository takes the room its working copy took (#1264):
holes stay holes, preallocated and zero-filled files stay allocated."""

import json
import os
import shutil

import pytest

from opstend import cli
from opstend.workloads import backup_store, sparse, sparse_restore, transfer
from test_backup_store import NEWER, OLDER, VOLUME, request, root  # noqa: F401

M = 1 << 20
BINARY = os.environ.get("RESTIC") or shutil.which("restic")


def fill(folder):
    with open(folder / "thin", "wb") as f:
        f.seek(2 * M)
        f.write(b"x" * M)
        f.truncate(16 * M)
    with open(folder / "reserved", "wb") as f:
        os.posix_fallocate(f.fileno(), 0, 4 * M)
    (folder / "zeros").write_bytes(bytes(4 * M))
    with open(folder / "small", "wb") as f:  # holes smaller than a piece restic stores
        for at in range(8):
            f.seek(at * 256 * 1024)
            f.write(os.urandom(4096))
        f.truncate(2 * M)
    os.utime(folder / "reserved", ns=(1_000_000_000, 1_000_000_000))


def used(path):
    return os.stat(path).st_blocks * 512


def backup(ident):
    backup_store.handle(request("begin", ident), holes=sparse_restore)
    volume = backup_store.Path(transfer.mirror_directory("notes")) / VOLUME
    if not volume.is_dir():
        volume.mkdir(mode=0o700)
        fill(volume)
    os.sync()
    said = request("commit", ident, volumes=[VOLUME])
    backup_store.handle(said, holes=sparse_restore)


def note():
    return backup_store.Path(transfer.mirror_directory("notes")) / sparse_restore.NOTE


@pytest.fixture
def two(root, monkeypatch):  # noqa: F811
    """Two backups: the older one is only in the repository."""
    if BINARY is None:
        pytest.skip("restic is not installed")
    monkeypatch.setenv("PATH", f"{os.path.dirname(BINARY)}:{os.environ['PATH']}")
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    backup(OLDER)
    backup(NEWER)
    return root / "notes" / OLDER


def test_an_unpacked_backup_takes_the_room_the_working_copy_took(two):
    mirror = backup_store.Path(transfer.mirror_directory("notes")) / VOLUME
    with open(mirror / "thin", "rb") as f:
        if not sparse.holes(f.fileno(), 16 * M):
            pytest.skip("the file system of the tests tells no holes")
    assert note().is_file()
    backup_store.handle(request("open", OLDER), holes=sparse_restore)
    found = two / VOLUME
    for name in ("thin", "reserved", "zeros", "small"):
        assert (found / name).read_bytes() == (mirror / name).read_bytes()
    assert not (two / sparse_restore.NOTE).exists()
    assert sorted(os.listdir(found)) == ["reserved", "small", "thin", "zeros"]
    assert used(found / "reserved") >= 4 * M and used(found / "zeros") >= 4 * M
    assert os.stat(found / "reserved").st_mtime_ns == 1_000_000_000
    # As the working copy has it, whatever this restic left out by itself.
    for name in ("thin", "small"):
        assert used(found / name) <= used(mirror / name) + 64 * 1024


def test_no_note_without_holes(root, monkeypatch):  # noqa: F811
    volume = root / "v" / VOLUME
    volume.mkdir(parents=True)
    (volume / "a").write_text("x")
    sparse_restore.write_note(root / "v", [VOLUME])
    assert not (root / "v" / sparse_restore.NOTE).exists()


def written(files):
    return json.dumps({"version": 1, "volumes": {VOLUME: files}})


@pytest.mark.parametrize(
    "said",
    [
        "x",
        "[]",
        json.dumps({"version": 2, "volumes": {}}),
        written({"../a": "0:5"}),
        written({"/a": "0:5"}),
        written({"a": "5:5,0:1"}),
        written({"a": "x"}),
        written({"a": 5}),
        written({f"{n}": "0:65536" for n in range(sparse_restore.FILES + 1)}),
    ],
)
def test_a_note_that_cannot_be_right_is_none(said):
    assert sparse_restore.read_note(said) is None


def test_a_note_that_does_not_fit_its_file_counts_as_none(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    (tmp_path / VOLUME).mkdir()
    with open(tmp_path / VOLUME / "a", "wb") as f:
        f.truncate(4 * M)
    sparse_restore.refill(tmp_path, {VOLUME: {"a": f"0:{8 * M}"}})
    assert used(tmp_path / VOLUME / "a") >= 4 * M


@pytest.mark.parametrize("why", ["reserve", "refused"])
def test_room_that_cannot_be_taken_again_changes_nothing_else(tmp_path, monkeypatch, caplog, why):
    (tmp_path / VOLUME).mkdir()
    for name in ("a", "b"):
        with open(tmp_path / VOLUME / name, "wb") as f:
            f.truncate(4 * M)
    if why == "reserve":
        monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 1 << 62)
    else:
        monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)

        def refuse(*_):
            raise OSError(95, "not supported")

        monkeypatch.setattr(sparse_restore, "_allocate", refuse)
    sparse_restore.refill(tmp_path, {})
    assert used(tmp_path / VOLUME / "a") < M
    assert len([r for r in caplog.records if r.name == "opstend.sparse"]) == 1


def test_the_command_hands_the_store_what_keeps_holes(monkeypatch):
    asked = []
    monkeypatch.setattr(backup_store, "cli", lambda holes=None: asked.append(holes) or 0)
    assert cli.main(["backup-store"]) == 0
    assert asked == [sparse_restore]


def test_a_noted_hole_is_only_punched_where_there_is_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    (tmp_path / VOLUME).mkdir()
    (tmp_path / VOLUME / "a").write_bytes(b"x" * 4 * M)
    sparse_restore.refill(tmp_path, {VOLUME: {"a": f"{M}:{M}"}})
    assert (tmp_path / VOLUME / "a").read_bytes() == b"x" * 4 * M


def test_where_nothing_can_be_punched_the_rest_is_still_done(tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    (tmp_path / VOLUME).mkdir()
    path = tmp_path / VOLUME / "a"
    with open(path, "wb") as f:  # zeros where a hole is noted, nothing allocated after it
        f.write(bytes(M))
        f.truncate(4 * M)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    real = sparse_restore._allocate

    def no_punching(fd, offset, length, mode=0):
        if mode:
            raise OSError(95, "not supported")
        real(fd, offset, length, mode)

    monkeypatch.setattr(sparse_restore, "_allocate", no_punching)
    sparse_restore.refill(tmp_path, {VOLUME: {"a": f"0:{M}"}})
    assert used(path) >= 3 * M + M
    assert os.stat(path).st_mtime_ns == 1_000_000_000
    assert path.read_bytes() == bytes(4 * M)


def test_a_later_backup_without_holes_leaves_no_note_of_the_earlier_one(root, monkeypatch):  # noqa: F811
    if BINARY is None:
        pytest.skip("restic is not installed")
    monkeypatch.setenv("PATH", f"{os.path.dirname(BINARY)}:{os.environ['PATH']}")
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 0)
    monkeypatch.setattr(transfer, "KEEP_FREE_SHARE", 0.0)
    backup(OLDER)
    volume = backup_store.Path(transfer.mirror_directory("notes")) / VOLUME
    with open(volume / "thin", "rb") as f:
        if not sparse.holes(f.fileno(), 16 * M):
            pytest.skip("the file system of the tests tells no holes")
    assert note().is_file()
    for name in ("thin", "small"):  # written again in full
        data = (volume / name).read_bytes()
        (volume / name).unlink()
        (volume / name).write_bytes(data)
    backup(NEWER)
    assert not note().exists()
