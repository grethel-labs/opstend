"""Holes of sparse files stay holes in a copy (#1264)."""

import errno
import io
import os
import tarfile

import pytest

from opstend.workloads import sparse, transfer

M = 1 << 20


def make(path, size=8 * M, data=(), prealloc=0):
    with open(path, "wb") as f:
        if prealloc:
            os.posix_fallocate(f.fileno(), 0, prealloc)
        f.truncate(size)
        for offset, length in data:
            f.seek(offset)
            f.write(b"x" * length)
    return path


def holes_of(path):
    with open(path, "rb") as f:
        return sparse.holes(f.fileno(), os.fstat(f.fileno()).st_size)


@pytest.fixture
def fiemap(tmp_path):
    """Real extent maps: only where the file system of the tests has them."""
    with open(make(tmp_path / "probe", data=[(0, 1)]), "rb") as f:
        try:
            list(sparse._extents(f.fileno(), 8 * M))
        except OSError as exc:
            pytest.skip(f"no FIEMAP here: {exc}")
    return tmp_path


def test_the_gaps_between_the_extents_are_the_holes(fiemap):
    assert holes_of(make(fiemap / "a", data=[(2 * M, M)])) == [(0, 2 * M), (3 * M, 5 * M)]


def test_preallocated_room_is_no_hole_however_often_it_was_read(fiemap):
    path = make(fiemap / "a", size=8 * M, prealloc=2 * M)
    assert holes_of(path) == [(2 * M, 6 * M)]
    path.read_bytes()
    assert holes_of(path) == [(2 * M, 6 * M)]


def test_a_long_map_is_read_page_by_page(fiemap, monkeypatch):
    monkeypatch.setattr(sparse, "PAGE", 2)
    path = make(fiemap / "a", data=[(n * M, 4096) for n in range(8)])
    assert [offset for offset, _ in holes_of(path)] == [n * M + 4096 for n in range(8)]


def test_small_gaps_and_what_goes_beyond_the_cap_are_plain_data(tmp_path, monkeypatch):
    path = make(tmp_path / "a")
    extents = [(0, M), (M + 4096, M), (4 * M, M), (6 * M, M)]
    monkeypatch.setattr(sparse, "_extents", lambda _fd, _size: iter(extents))
    assert holes_of(path) == [(2 * M + 4096, 2 * M - 4096), (5 * M, M), (7 * M, M)]
    monkeypatch.setattr(sparse, "MOST", 2)
    assert holes_of(path) == [(2 * M + 4096, 2 * M - 4096), (5 * M, M)]


@pytest.mark.parametrize(("zfs", "found"), [(True, True), (False, False)])
def test_without_extent_maps_only_zfs_is_asked_for_its_holes(tmp_path, monkeypatch, zfs, found):
    def none(_fd, _size):
        raise OSError(errno.EOPNOTSUPP, "no FIEMAP")
        yield

    monkeypatch.setattr(sparse, "_extents", none)
    monkeypatch.setattr(sparse, "_on_zfs", lambda _fd: zfs)
    assert bool(holes_of(make(tmp_path / "a"))) is found


@pytest.mark.parametrize(
    "said",
    ["x", "0", "0:0", "-1:5", "5:5,0:2", "0:5,4:5", "90:20", "0:1," * 1001],
)
def test_a_list_of_holes_from_elsewhere_is_checked(said):
    with pytest.raises(ValueError, match="holes"):
        sparse.parse(said.rstrip(","), 100)


def stream(source, previous=None):
    out = io.BytesIO()
    manifest = transfer.export(str(source), out, [], previous)
    return out.getvalue(), manifest


@pytest.fixture
def volumes(tmp_path, monkeypatch):
    """Two volumes; the source's file has data at 2 MiB and holes around it."""
    source, target = tmp_path / "source", tmp_path / "target"
    source.mkdir()
    target.mkdir()
    make(source / "db", data=[(2 * M, M)])
    monkeypatch.setattr(sparse, "holes", lambda _fd, size: [(0, 2 * M), (3 * M, 5 * M)])
    return source, target


def test_holes_stay_holes_in_the_copy(volumes):
    source, target = volumes
    sent, _ = stream(source)
    got = transfer.receive(str(target), io.BytesIO(sent), [], chown=False)
    assert got["files"] == 1
    assert (target / "db").read_bytes() == (source / "db").read_bytes()
    assert os.stat(target / "db").st_blocks * 512 < 2 * M


def test_an_older_receiver_gets_the_whole_file(volumes):
    source, _ = volumes
    sent, _ = stream(source)
    with tarfile.open(fileobj=io.BytesIO(sent), mode="r|") as tar:
        for member in tar:
            if member.name == "db":
                assert tar.extractfile(member).read() == (source / "db").read_bytes()


def test_data_where_a_hole_was_said_stops_the_copy(volumes):
    _, target = volumes
    member = tarfile.TarInfo("db")
    member.size = M
    member.pax_headers = {"OPSTEND.holes": f"0:{M}"}
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        tar.addfile(member, io.BytesIO(b"\0" * (M - 1) + b"x"))
    with pytest.raises(ValueError, match="holes"):
        transfer.receive(str(target), io.BytesIO(out.getvalue()), [], chown=False)


def test_data_found_where_the_map_has_a_hole_is_sent_after_all(volumes, monkeypatch):
    """A map that is wrong, or a program writing just then: one pass still has it all."""
    source, target = volumes
    monkeypatch.setattr(sparse, "holes", lambda _fd, _size: [(2 * M, M)])  # that is data
    sent, manifest = stream(source)
    transfer.receive(str(target), io.BytesIO(sent), [], chown=False)
    assert (target / "db").read_bytes() == (source / "db").read_bytes()
    assert manifest["files"]["db"][1] == 8 * M


def test_the_room_counts_what_will_be_written(volumes, monkeypatch):
    source, target = volumes
    assert transfer.room(str(source), str(target))["bytes"] == M
    sent, _ = stream(source)
    asked = []
    monkeypatch.setattr(transfer, "_room", lambda _top, wanted: asked.append(wanted))
    transfer.receive(str(target), io.BytesIO(sent), [], chown=False, keep_free=True)
    assert asked == [M]


def test_a_real_copy_keeps_holes_and_preallocated_room_apart(fiemap):
    source, target = fiemap / "source", fiemap / "target"
    source.mkdir()
    target.mkdir()
    make(source / "db", size=8 * M, data=[(4 * M, M)], prealloc=2 * M)
    sent, _ = stream(source)
    transfer.receive(str(target), io.BytesIO(sent), [], chown=False)
    assert (target / "db").read_bytes() == (source / "db").read_bytes()
    # The preallocated 2 MiB are written out again, and the data; the rest takes no room.
    assert 3 * M <= os.stat(target / "db").st_blocks * 512 < 4 * M


def test_under_the_cap_the_largest_holes_are_named(tmp_path, monkeypatch):
    extents = [(M, M), (3 * M, M), (7 * M, M)]
    monkeypatch.setattr(sparse, "_extents", lambda _fd, _size: iter(extents))
    monkeypatch.setattr(sparse, "MOST", 2)
    assert holes_of(make(tmp_path / "a")) == [(0, M), (4 * M, 3 * M)]
