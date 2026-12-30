"""A container made again keeps its data writable (#579).

Podman's `--userns=auto` may give a container that is made again another range of host
IDs than before. `volume_owner` moves a volume's files from the recorded range to the
new one, keeping each file's user inside the container. Only root may give files to
another user, so these tests walk real folders and stand in for the calls that change
owners (`FakeDisk`); a real run as root is the lab test.
"""

import asyncio
import json
import os
import stat
import struct
import subprocess

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.agent import check as agent_check
from opstend.workloads import volume_owner as vo
from opstend.workloads.volume_owner import Maps, Records, Refused, Volume

P = vo.POOL[0]


def maps(host: int, size: int = 1000) -> Maps:
    return Maps([(0, host, size)], [(0, host, size)])


OLD = maps(P + 100)
NEW = maps(P + 5000)  # another place in the pool, as after other ranges were freed


class Stop(Exception):
    """The helper died here."""


class FakeDisk(vo.Disk):
    """Owners, modes and extended attributes by inode, as root would see them. A change
    of owner clears set-user-ID, set-group-ID and file capabilities, as Linux does."""

    def __init__(self, owners=None, stop_after=None):
        self.owners: dict[int, tuple[int, int]] = dict(owners or {})
        self.modes: dict[int, int] = {}
        self.attrs: dict[int, dict[str, bytes]] = {}
        self.changes = 0
        self.stop_after = stop_after

    def owner(self, info):
        return self.owners.get(info.st_ino, (info.st_uid, info.st_gid))

    def xattrs(self, fd):
        return dict(self.attrs.get(os.fstat(fd).st_ino, {}))

    def _changed(self, ino, uid, gid, mode):
        if self.stop_after is not None and self.changes >= self.stop_after:
            raise Stop()
        self.changes += 1
        self.owners[ino] = (uid, gid)
        self.modes[ino] = self.modes.get(ino, mode) & ~(stat.S_ISUID | stat.S_ISGID)
        self.attrs.get(ino, {}).pop(vo.CAPABILITY, None)

    def chown_fd(self, fd, info, uid, gid):
        self._changed(os.fstat(fd).st_ino, uid, gid, stat.S_IMODE(info.st_mode))

    def chown_at(self, parent, name, info, uid, gid):
        self._changed(info.st_ino, uid, gid, stat.S_IMODE(info.st_mode))

    def set_xattr(self, fd, name, value):
        self.attrs.setdefault(os.fstat(fd).st_ino, {})[name] = value

    def chmod_fd(self, fd, mode):
        self.modes[os.fstat(fd).st_ino] = mode


def ino(path) -> int:
    return os.lstat(path).st_ino


def volume(tmp_path, name="opstend-notes-data") -> Volume:
    folder = tmp_path / "vol"
    folder.mkdir(parents=True, exist_ok=True)
    return Volume(name, str(folder), "2026-12-22T08:00:00Z")


def tree(tmp_path) -> tuple[Volume, dict[str, int]]:
    """A volume as an application leaves it: its own user, root of the container, a
    hard link, a link that points out of the volume."""
    v = volume(tmp_path)
    root = tmp_path / "vol"
    (root / "db").mkdir()
    (root / "db" / "data.sqlite").write_text("x")
    (root / "db" / "same").hardlink_to(root / "db" / "data.sqlite")
    (root / "config").write_text("y")
    outside = tmp_path / "outside"
    outside.write_text("not the volume's")
    (root / "out").symlink_to(outside)
    return v, {
        ".": ino(root),
        "db": ino(root / "db"),
        "data": ino(root / "db" / "data.sqlite"),
        "config": ino(root / "config"),
        "out": ino(root / "out"),
        "outside": ino(outside),
    }


def owners_in(m: Maps, inside: dict[int, int]) -> dict[int, tuple[int, int]]:
    return {i: (m.uid[0][1] + u, m.gid[0][1] + u) for i, u in inside.items()}


def nobody_runs():
    return []


def test_ids_keep_their_user_inside_the_container():
    assert vo.shift(P + 100 + 70, OLD.uid, NEW.uid) == P + 5000 + 70
    assert vo.shift(0, OLD.uid, NEW.uid) == 0, "root of the host made the folder; it stays"
    with pytest.raises(Refused) as foreign:
        vo.shift(P + 3000, OLD.uid, NEW.uid)
    assert foreign.value.reason == "foreign"
    with pytest.raises(Refused) as outside:
        vo.shift(P + 100 + 1500, [(0, P + 100, 2000)], NEW.uid)
    assert outside.value.reason == "outside" and outside.value.details["inside"] == 1500


def test_a_range_outside_opstends_ids_is_refused():
    with pytest.raises(Refused):
        vo.check_pool(maps(1000))  # IDs of the host's own users
    with pytest.raises(Refused):
        vo.check_pool(maps(vo.POOL[1] - 10))  # runs past the end of the pool
    with pytest.raises(Refused):
        vo.check_pool(Maps([], []))
    vo.check_pool(NEW)


def test_a_shifted_range_gets_the_data_back(tmp_path):
    """The case seen live: the container came back with another range; its files are
    moved to it, each with the same user inside the container."""
    v, n = tree(tmp_path)
    inside = {n["."]: 0, n["db"]: 70, n["data"]: 70, n["config"]: 0, n["out"]: 70}
    disk = FakeDisk(owners_in(OLD, inside) | {n["outside"]: (0, 0)})
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    assert vo.follow(v, NEW, records, disk, nobody_runs) == {"moved": 5, "left": 0}
    assert disk.owners == owners_in(NEW, inside) | {n["outside"]: (0, 0)}
    assert disk.owners[n["outside"]] == (0, 0), "the file a link points to is not touched"
    assert records.owner(v) == NEW
    # The same range again: nothing to do, nothing walked.
    again = FakeDisk(disk.owners)
    assert vo.follow(v, NEW, records, again, nobody_runs) == {"moved": 0, "left": 0}
    assert again.changes == 0


def test_a_hard_link_is_moved_once(tmp_path):
    v, n = tree(tmp_path)
    disk = FakeDisk(owners_in(OLD, {n["data"]: 70}))
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    vo.follow(v, NEW, records, disk, nobody_runs)
    assert disk.changes == 1 and disk.owners[n["data"]] == (P + 5070, P + 5070)


def test_a_move_cut_off_halfway_ends_right_when_run_again_even_where_ranges_overlap(tmp_path):
    """Old and new range overlap: from an ID alone one cannot tell whether a file was
    moved already. The list written before the first change says where each one goes."""
    v = volume(tmp_path)
    root = tmp_path / "vol"
    for i in range(40):
        (root / f"f{i}").write_text(str(i))
    old, new = maps(P + 100), maps(P + 600)  # 500 apart, 1000 wide: they overlap
    inside = {ino(root / f"f{i}"): i * 20 for i in range(40)}  # 0 … 780
    start = owners_in(old, inside)
    records = Records(tmp_path / "records")
    records.keep(v, old)
    broken = FakeDisk(start, stop_after=20)
    with pytest.raises(Stop):
        vo.follow(v, new, records, broken, nobody_runs)
    assert records.owner(v) == old and records.moving(v) is not None
    finish = FakeDisk(broken.owners)
    vo.follow(v, new, records, finish, nobody_runs)
    assert finish.owners == owners_in(new, inside), "each file once, to its own place"
    assert records.owner(v) == new and records.moving(v) is None


def test_a_file_the_new_range_has_no_place_for_stops_it_before_anything_changed(tmp_path):
    v = volume(tmp_path)
    root = tmp_path / "vol"
    (root / "small").write_text("a")
    (root / "big").write_text("b")
    old = Maps([(0, P + 100, 2000)], [(0, P + 100, 2000)])
    disk = FakeDisk({ino(root / "small"): (P + 110, P + 110), ino(root / "big"): (P + 1600,) * 2})
    records = Records(tmp_path / "records")
    records.keep(v, old)
    with pytest.raises(Refused) as refused:
        vo.follow(v, NEW, records, disk, nobody_runs)  # NEW is 1000 wide
    assert refused.value.reason == "outside" and refused.value.details["path"] == "big"
    assert disk.changes == 0 and records.owner(v) == old and records.moving(v) is None


def test_without_a_record_nothing_is_guessed(tmp_path):
    """A volume of an older OpsTend whose container is gone: its files belong to a range
    nobody wrote down. The step fails and changes nothing."""
    v, n = tree(tmp_path)
    disk = FakeDisk(owners_in(OLD, {n["data"]: 70}))
    records = Records(tmp_path / "records")
    with pytest.raises(Refused) as refused:
        vo.follow(v, NEW, records, disk, nobody_runs)
    assert refused.value.reason == "unknown" and refused.value.details["path"] == "db/data.sqlite"
    assert disk.changes == 0 and records.owner(v) is None
    # A new volume (only the host's root owns its folder) is simply recorded.
    fresh = volume(tmp_path / "fresh", "opstend-notes-fresh")
    assert vo.follow(fresh, NEW, records, FakeDisk(), nobody_runs) == {"moved": 0, "left": 0}
    assert records.owner(fresh) == NEW


def test_before_removal_the_running_range_is_recorded_once(tmp_path):
    v, n = tree(tmp_path)
    disk = FakeDisk(owners_in(OLD, {n["data"]: 70, n["."]: 0}))
    records = Records(tmp_path / "records")
    assert vo.remember(v, OLD, records, disk) == {"recorded": True}
    assert records.owner(v) == OLD
    # Later calls never overwrite what `follow` keeps up to date.
    assert vo.remember(v, NEW, records, disk) == {"recorded": False}
    assert records.owner(v) == OLD
    # Files that do not follow the container are not recorded as if they did.
    other = volume(tmp_path / "other", "opstend-notes-other")
    (tmp_path / "other" / "vol" / "x").write_text("x")
    wrong = FakeDisk({ino(tmp_path / "other" / "vol" / "x"): (P + 9000, P + 9000)})
    assert vo.remember(other, OLD, records, wrong) == {"recorded": False}
    assert records.owner(other) is None


def test_a_record_of_an_earlier_volume_of_that_name_does_not_count(tmp_path):
    v = volume(tmp_path)
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    again = Volume(v.name, v.folder, "2026-12-23T08:00:00Z")  # removed and made anew
    assert records.owner(again) is None


def test_nothing_moves_while_a_container_uses_the_volume(tmp_path):
    v, n = tree(tmp_path)
    disk = FakeDisk(owners_in(OLD, {n["data"]: 70}))
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    with pytest.raises(Refused) as refused:
        vo.follow(v, NEW, records, disk, lambda: ["notes-backup-1"])
    assert (
        refused.value.reason == "in_use" and "notes-backup-1" in refused.value.details["containers"]
    )
    assert disk.changes == 0 and records.owner(v) == OLD


def closed_folder(disk: FakeDisk, n: dict[str, int]) -> bool:
    """Nobody may enter: root of the host owns the volume's folder, mode 000."""
    return disk.owners[n["."]] == (0, 0) and disk.modes[n["."]] == 0


def test_a_volume_is_closed_until_its_new_container_has_its_data(tmp_path):
    """A reboot between making the container and moving its data: Podman starts the
    container (`--restart=always`), but its data is closed to it, so it cannot write
    beside files of the old range. The next `follow` moves them and opens the folder,
    with its owner in the new range and its mode as before."""
    v, n = tree(tmp_path)
    (tmp_path / "vol").chmod(0o750)
    inside = {n["."]: 70, n["db"]: 70, n["data"]: 70}
    disk = FakeDisk(owners_in(OLD, inside))
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    assert vo.close(v, records, disk) == {"closed": True}
    assert closed_folder(disk, n)
    assert vo.close(v, records, disk) == {"closed": False}, "closing twice keeps the first"
    assert records.closed(v)["uid"] == P + 170
    vo.follow(v, NEW, records, disk, nobody_runs)
    assert disk.owners == owners_in(NEW, inside)
    assert disk.modes[n["."]] == 0o750 and records.closed(v) is None


def test_a_move_cut_off_keeps_the_volume_closed_and_the_next_run_opens_it(tmp_path):
    v, n = tree(tmp_path)
    inside = {n["."]: 0, n["db"]: 70, n["data"]: 70, n["config"]: 0, n["out"]: 70}
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    broken = FakeDisk(owners_in(OLD, inside), stop_after=3)
    vo.close(v, records, broken)
    broken.changes = 0  # closing counted two changes
    with pytest.raises(Stop):
        vo.follow(v, NEW, records, broken, nobody_runs)
    assert closed_folder(broken, n), "half moved: still closed to every container"
    with pytest.raises(Refused) as refused:
        vo.open_again(v, records, broken)  # the plan's undo opens nothing half done
    assert refused.value.reason == "moving" and closed_folder(broken, n)
    finish = FakeDisk(broken.owners)
    finish.modes = dict(broken.modes)
    vo.follow(v, NEW, records, finish, nobody_runs)
    assert finish.owners == owners_in(NEW, inside)
    assert records.closed(v) is None and records.moving(v) is None


def test_a_plan_that_failed_before_any_move_opens_the_volume_as_it_was(tmp_path):
    v, n = tree(tmp_path)
    (tmp_path / "vol").chmod(0o700)
    disk = FakeDisk(owners_in(OLD, {n["."]: 0}))
    records = Records(tmp_path / "records")
    vo.close(v, records, disk)
    assert closed_folder(disk, n)
    vo.open_again(v, records, disk)
    assert disk.owners[n["."]] == (P + 100, P + 100) and disk.modes[n["."]] == 0o700
    assert vo.open_again(v, records, disk) == {"closed": False}  # nothing closed: nothing


def test_an_inode_used_again_by_another_file_is_left_as_it_is(tmp_path):
    """The list of a cut-off move names inodes. One that now has an owner that is
    neither the listed one nor the new one is another file: it stays, and is counted."""
    v, n = tree(tmp_path)
    plan = {
        str(n["data"]): [P + 5070, P + 5070, -1, {}, P + 170, P + 170],
        str(n["config"]): [P + 5000, P + 5000, 0o4755, {}, P + 100, P + 100],
    }
    disk = FakeDisk({n["data"]: (P + 170, P + 170), n["config"]: (P + 5033, P + 5033)})
    with vo._root(v.folder) as root:
        assert vo.apply(root, plan, disk) == (1, 1)
    assert disk.owners[n["config"]] == (P + 5033, P + 5033)
    assert n["config"] not in disk.modes, "no set-user-ID on a file that was not listed"


def acl(*entries: tuple[int, int, int]) -> bytes:
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *e) for e in entries)


def test_set_id_bits_capabilities_and_acls_come_along(tmp_path):
    v = volume(tmp_path)
    root = tmp_path / "vol"
    tool = root / "tool"
    tool.write_text("#!")
    tool.chmod(0o4755)
    shared = root / "shared"
    shared.mkdir()
    shared.chmod(0o2775)
    disk = FakeDisk({ino(tool): (P + 100, P + 100), ino(shared): (P + 170, P + 170)})
    cap = struct.pack("<IIIIII", vo._CAP_V3 | 1, 0x400, 0, 0, 0, P + 100)
    disk.attrs[ino(tool)] = {vo.CAPABILITY: cap}
    named = acl((0x01, 7, 0xFFFFFFFF), (0x02, 6, P + 170), (0x08, 5, P + 133), (0x20, 5, 0))
    disk.attrs[ino(shared)] = {vo.ACL_ACCESS: named, vo.ACL_DEFAULT: named}
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    vo.follow(v, NEW, records, disk, nobody_runs)
    assert disk.modes[ino(tool)] == 0o4755, "set-user-ID is set again after the change"
    assert disk.modes[ino(shared)] == 0o2775
    moved_cap = disk.attrs[ino(tool)][vo.CAPABILITY]
    assert struct.unpack_from("<I", moved_cap, 20)[0] == P + 5000, "capabilities' root moves"
    assert moved_cap[:20] == cap[:20]
    moved = acl((0x01, 7, 0xFFFFFFFF), (0x02, 6, P + 5070), (0x08, 5, P + 5033), (0x20, 5, 0))
    assert disk.attrs[ino(shared)][vo.ACL_ACCESS] == moved
    assert disk.attrs[ino(shared)][vo.ACL_DEFAULT] == moved


def test_other_extended_attributes_stay_as_they_are(tmp_path):
    """A known gap: IDs an application keeps in its own attributes (`user.*`) or inside
    its files are not translated; only the owner of the file moves."""
    v = volume(tmp_path)
    f = tmp_path / "vol" / "f"
    f.write_text("x")
    disk = FakeDisk({ino(f): (P + 100, P + 100)})
    disk.attrs[ino(f)] = {"user.owner": str(P + 100).encode()}
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    vo.follow(v, NEW, records, disk, nobody_runs)
    assert disk.owners[ino(f)] == (P + 5000, P + 5000)
    assert disk.attrs[ino(f)] == {"user.owner": str(P + 100).encode()}


def test_a_link_to_a_folder_is_not_entered(tmp_path):
    v = volume(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "secret").write_text("host file")
    (tmp_path / "vol" / "jump").symlink_to(elsewhere)
    with vo._root(v.folder) as fd:
        seen = [e.path for e in vo._tree(fd)]
    assert seen == [".", "jump"]


def test_records_are_roots_alone(tmp_path):
    v = volume(tmp_path)
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    assert stat.S_IMODE(os.stat(tmp_path / "records").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(tmp_path / "records" / f"{v.name}.json").st_mode) == 0o600


# --- the request ----------------------------------------------------------------------------


def facts(monkeypatch, tmp_path, *, app="notes", running=False, m=NEW, mounted=None, owner="notes"):
    v = volume(tmp_path)
    monkeypatch.setattr(
        vo, "container_facts", lambda c: (app, running, m, set(mounted or [v.name]))
    )
    monkeypatch.setattr(vo, "volume_facts", lambda name: (owner, Volume(name, v.folder, v.created)))
    monkeypatch.setattr(vo, "running_with", lambda name: [])
    return v


@pytest.mark.parametrize(
    "request_",
    [
        {"action": "chown", "container": "notes-db", "volumes": ["opstend-notes-data"]},
        {"action": "follow", "container": "../etc", "volumes": ["opstend-notes-data"]},
        {"action": "follow", "container": "notes-db", "volumes": ["/var/lib/opstend"]},
        {"action": "follow", "container": "notes-db", "volumes": ["data"]},
        {"action": "follow", "container": "notes-db", "volumes": []},
        {"action": "follow", "container": "notes-db"},
    ],
)
def test_only_named_opstend_volumes_are_asked_for(monkeypatch, tmp_path, request_):
    facts(monkeypatch, tmp_path)
    with pytest.raises(Refused) as refused:
        vo.handle(request_, Records(tmp_path / "records"), FakeDisk())
    assert refused.value.reason == "request"


def test_a_volume_of_another_application_or_not_mounted_is_refused(monkeypatch, tmp_path):
    ask = {"action": "follow", "container": "notes-db", "volumes": ["opstend-notes-data"]}
    facts(monkeypatch, tmp_path, owner="other")
    with pytest.raises(Refused):
        vo.handle(ask, Records(tmp_path / "records"), FakeDisk())
    facts(monkeypatch, tmp_path, mounted=["opstend-notes-cache"])
    with pytest.raises(Refused):
        vo.handle(ask, Records(tmp_path / "records"), FakeDisk())
    facts(monkeypatch, tmp_path, app="other")
    with pytest.raises(Refused):
        vo.handle({**ask, "volumes": ["opstend-notes-data"]}, Records(tmp_path), FakeDisk())
    facts(monkeypatch, tmp_path, m=maps(1000))  # a container in the host's own IDs
    with pytest.raises(Refused) as refused:
        vo.handle(ask, Records(tmp_path / "records"), FakeDisk())
    assert refused.value.reason == "no_range"


def test_a_running_container_is_not_given_its_data_under_its_feet(monkeypatch, tmp_path):
    v = facts(monkeypatch, tmp_path, running=True)
    f = tmp_path / "vol" / "f"
    f.write_text("x")
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    disk = FakeDisk({ino(f): (P + 100, P + 100)})
    ask = {"action": "follow", "container": "notes-db", "volumes": [v.name]}
    with pytest.raises(Refused) as refused:
        vo.handle(ask, records, disk)
    assert refused.value.reason == "in_use" and disk.changes == 0


def test_remember_without_a_container_does_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(vo, "container_facts", lambda c: None)
    ask = {"action": "remember", "container": "notes-db", "volumes": ["opstend-notes-data"]}
    assert vo.handle(ask, Records(tmp_path / "records"), FakeDisk()) == {"volumes": {}}


def test_a_refusal_is_said_in_plain_words():
    said = json.dumps({"refused": "unknown", "path": "db/data.sqlite"})
    text = vo.explain(f"warning\n{said}", "notes-db")
    assert "notes-db" in text and "db/data.sqlite" in text and "changed nothing" in text
    assert "backup" in vo.explain(said, "x")
    assert "right now" in vo.explain(json.dumps({"refused": "in_use", "containers": "a"}), "x")
    assert "boom" in vo.explain("boom", "x")


def test_the_agent_runs_only_the_fixed_command():
    from opstend.workloads.plan import OPSTEND

    agent_check([OPSTEND, "volume-owner"])
    for argv in ([OPSTEND, "volume-owner", "/etc"], [OPSTEND, "volume-owner", "--path=/"]):
        with pytest.raises(PermissionError):
            agent_check(argv)


# --- in the plan ----------------------------------------------------------------------------


def test_a_container_with_data_is_created_given_its_data_and_only_then_started():
    from opstend.workloads.plan import OPSTEND, podman_plan
    from test_backups import app

    plan = podman_plan(app(), "10.0.0.1", [])
    argv = [c.argv for c in plan]
    for container, volume in (
        ("notes-db", "opstend-notes-db"),
        ("notes-web", "opstend-notes-cache"),
    ):
        create = next(
            i for i, a in enumerate(argv) if a[:2] == ["podman", "create"] and container in a
        )
        # `--replace` removes the container there is: its range is noted and its data
        # closed before; a failed plan opens it again.
        prepare = plan[create - 1]
        assert prepare.argv == [OPSTEND, "volume-owner"] and prepare.check
        assert json.loads(prepare.stdin_text)["action"] == "prepare"
        assert prepare.undo == [OPSTEND, "volume-owner"]
        assert json.loads(prepare.undo_stdin)["action"] == "open"
        follow = create + 1
        assert argv[follow] == [OPSTEND, "volume-owner"]
        assert json.loads(plan[follow].stdin_text) == {
            "action": "follow",
            "container": container,
            "volumes": [volume],
        }
        assert plan[follow].check, "a refusal stops the plan"
        assert argv[follow + 1] == ["podman", "start", container]
        assert "--userns=auto" in argv[create], "every container keeps its own range"
    assert not any(a[:3] == ["podman", "run", "--detach"] and "notes-db" in a for a in argv)
    # Only created (to prepare a move): the data follows, nothing starts.
    quiet = [c.argv for c in podman_plan(app(), "10.0.0.1", [], start=False)]
    assert [OPSTEND, "volume-owner"] in quiet
    assert not any(a[:2] == ["podman", "start"] for a in quiet)


def test_before_removal_the_range_is_noted_and_never_when_the_data_goes_too():
    from opstend.workloads.plan import OPSTEND, removal_plan
    from test_backups import app

    plan = removal_plan(app())
    notes = [c for c in plan if c.argv == [OPSTEND, "volume-owner"]]
    assert [json.loads(c.stdin_text)["action"] for c in notes] == ["remember", "remember"]
    first_rm = next(i for i, c in enumerate(plan) if c.argv[:2] == ["podman", "rm"])
    assert all(plan.index(c) < first_rm for c in notes) and not any(c.check for c in notes)
    purged = removal_plan(app(), purge_data=True)
    forgets = [c for c in purged if c.argv == [OPSTEND, "volume-owner"]]
    assert [json.loads(c.stdin_text)["action"] for c in forgets] == ["forget", "forget"]
    last_volume_rm = max(
        i for i, c in enumerate(purged) if c.argv[:3] == ["podman", "volume", "rm"]
    )
    assert all(purged.index(c) > last_volume_rm for c in forgets), "after the data is gone"
    assert not any(c.check for c in forgets)


def test_records_of_a_deleted_volume_go_and_of_a_present_one_stay(monkeypatch, tmp_path):
    v = volume(tmp_path)
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    records.keep_closed(v, {"uid": 0, "gid": 0, "mode": 0o755})
    ask = {"action": "forget", "container": "notes-db", "volumes": [v.name]}
    monkeypatch.setattr(vo, "volume_facts", lambda name: ("notes", v))  # still there
    assert vo.handle(ask, records, FakeDisk()) == {"forgotten": []}
    assert records.owner(v) == OLD
    monkeypatch.setattr(vo, "volume_facts", lambda name: None)  # deleted
    assert vo.handle(ask, records, FakeDisk()) == {"forgotten": [v.name]}
    assert records.owner(v) is None and records.closed(v) is None
    assert not list((tmp_path / "records").iterdir())


def test_create_is_held_to_the_same_walls_as_run():
    from opstend.workloads.plan import podman_plan
    from test_backups import app

    create = next(
        c.argv for c in podman_plan(app(), "10.0.0.1", []) if c.argv[:2] == ["podman", "create"]
    )
    run = ["podman", "run", "--detach", *create[2:]]
    agent_check(create)
    variants = [
        lambda a: [("--userns=host" if x == "--userns=auto" else x) for x in a],
        lambda a: [*a[:2], "--privileged", *a[2:]],
        lambda a: [*a[:2], "--volume", "/etc:/x", *a[2:]],
        lambda a: [*a[:2], "--cap-add=SYS_ADMIN", *a[2:]],
        lambda a: [x for x in a if x != "--cap-drop=ALL"],
    ]

    def verdict(argv):
        try:
            agent_check(argv)
        except PermissionError:
            return "refused"
        return "allowed"

    for change in variants:
        assert verdict(change(create)) == verdict(change(run))
    for change in variants[:4]:
        assert verdict(change(create)) == "refused"
    agent_check(["podman", "start", "notes-db"])


async def test_a_refused_move_stops_the_plan_with_a_sentence():
    from opstend.adapters.runner import Result
    from opstend.workloads import manager
    from opstend.workloads.plan import podman_plan
    from test_backups import app

    ran = []
    asked = []

    class Host:
        async def run(self, argv, **kw):
            ran.append(argv)
            if argv[1:] == ["volume-owner"]:
                asked.append(json.loads(kw["input_data"])["action"])
            if asked[-1:] == ["follow"] and argv[1:] == ["volume-owner"]:
                said = json.dumps({"refused": "unknown", "path": "base/1"})
                return Result(argv, 3, "", said)
            return Result(argv, 0, "", "")

    with pytest.raises(RuntimeError) as failed:
        await manager.execute(podman_plan(app(), "10.0.0.1", []), Host(), None)
    assert "notes-db" in str(failed.value) and "changed nothing" in str(failed.value)
    assert not any(a[:2] == ["podman", "start"] for a in ran), "it never started"
    assert ["podman", "rm", "-f", "notes-db"] in ran, "what was made is undone"
    assert asked == ["prepare", "follow", "open"], "and the closed data is opened again"


def test_without_its_container_only_the_applications_own_volume_is_closed(monkeypatch, tmp_path):
    v = facts(monkeypatch, tmp_path)
    monkeypatch.setattr(vo, "container_facts", lambda c: None)  # not made yet
    records, disk = Records(tmp_path / "records"), FakeDisk()
    ask = {"action": "prepare", "container": "notes-db", "volumes": [v.name]}
    assert vo.handle(ask, records, disk) == {"volumes": {v.name: {"closed": True}}}
    with pytest.raises(Refused):
        vo.handle({**ask, "container": "other-db"}, records, disk)
    with pytest.raises(Refused):
        vo.handle({**ask, "action": "follow"}, records, disk)  # follow needs the container
    assert vo.handle({**ask, "action": "open"}, records, disk) == {
        "volumes": {v.name: {"closed": False}}
    }


# --- the container there is saves its data before it is closed -------------------------------


def saving(monkeypatch, tmp_path, *, running, ends=True, asks=None, ident=None):
    """A container that writes its data when it is told to stop, as databases do."""
    v = facts(monkeypatch, tmp_path, running=running)
    records, disk = Records(tmp_path / "records"), FakeDisk()
    seen: list[str] = []

    def podman(argv, **kw):
        closed = "closed" if records.closed(v) is not None else "open"
        seen.append(f"{' '.join(argv[1:])}: {closed}")
        if argv[1] in ("stop", "start") and ends:
            facts(monkeypatch, tmp_path, running=argv[1] == "start")
        out = (
            json.dumps([{"Id": ident, "Config": {"StopTimeout": asks}}])
            if argv[1] == "container"
            else ""
        )
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(vo.subprocess, "run", podman)
    return {"container": "notes-db", "volumes": [v.name]}, records, disk, seen


def test_a_running_container_is_stopped_before_its_data_is_closed(monkeypatch, tmp_path):
    """It could not save what it keeps in memory otherwise, and that was lost."""
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True)
    vo.handle({"action": "prepare", **ask}, records, disk)
    assert seen == [
        "container inspect --format json notes-db: open",
        "stop --time 30 notes-db: open",
    ]


def test_images_are_there_before_anything_is_stopped():
    """The application is down only while its container is made, not for a download."""
    from opstend.workloads.plan import podman_plan
    from test_backups import app

    plan = podman_plan(app(), "10.0.0.1", [])
    pulls = [i for i, c in enumerate(plan) if c.argv[:2] == ["podman", "pull"]]
    stops = [i for i, c in enumerate(plan) if '"prepare"' in (c.stdin_text or "")]
    assert pulls and stops and max(pulls) < min(stops)


def test_a_container_that_needs_longer_to_save_gets_it(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True, asks=120)
    vo.handle({"action": "prepare", **ask}, records, disk)
    assert seen[-1] == "stop --time 120 notes-db: open"


def test_a_container_that_does_not_end_keeps_its_data(monkeypatch, tmp_path):
    ask, records, disk, _ = saving(monkeypatch, tmp_path, running=True, ends=False)
    with pytest.raises(Refused, match="runs_on"):
        vo.handle({"action": "prepare", **ask}, records, disk)
    assert disk.changes == 0
    assert records.closed(vo.volume_facts(ask["volumes"][0])[1]) is None
    assert "Nothing was changed" in vo.explain('{"refused": "runs_on"}', "notes-db")


def test_what_shares_the_data_saves_it_too(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True)
    monkeypatch.setattr(vo, "running_with", lambda name: ["notes-db", "notes-worker"])
    vo.handle({"action": "prepare", **ask}, records, disk)
    assert seen[-1] == "stop --time 30 notes-db notes-worker: open"
    vo.handle({"action": "open", **ask}, records, disk)
    assert next(x for x in seen if x.startswith("start")) == "start notes-db: open"


def test_the_new_container_is_not_started_in_place_of_the_old_one(monkeypatch, tmp_path):
    """It has the name of the one that was stopped, but the data is not its own yet."""
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True, ident="1a2b")
    vo.handle({"action": "prepare", **ask}, records, disk)
    vo.handle({"action": "open", **ask}, records, disk)
    assert seen[-1] == "start 1a2b: open"


def test_what_another_application_runs_is_left_alone(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=False)
    mine = vo.container_facts("notes-db")
    monkeypatch.setattr(vo, "running_with", lambda name: ["other-db"])
    monkeypatch.setattr(
        vo, "container_facts", lambda c: ("other", True, *mine[2:]) if c == "other-db" else mine
    )
    vo.handle({"action": "prepare", **ask}, records, disk)
    assert seen == []


def test_closing_that_fails_half_way_leaves_it_running(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True)

    def broken(root, mode):
        raise OSError("read-only file system")

    chmod = disk.chmod_fd
    monkeypatch.setattr(disk, "chmod_fd", lambda *a: (setattr(disk, "chmod_fd", chmod), broken(*a)))
    with pytest.raises(OSError, match="read-only"):
        vo.handle({"action": "prepare", **ask}, records, disk)
    assert seen[-1] == "start notes-db: open"


def test_it_runs_again_when_the_plan_failed(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True)
    vo.handle({"action": "prepare", **ask}, records, disk)
    vo.handle({"action": "open", **ask}, records, disk)
    assert seen[2:] == ["start notes-db: open"]


def test_a_stopped_container_is_not_started_when_the_plan_failed(monkeypatch, tmp_path):
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=False)
    vo.handle({"action": "prepare", **ask}, records, disk)
    vo.handle({"action": "open", **ask}, records, disk)
    assert seen == []


def test_nothing_is_started_when_the_container_is_gone(monkeypatch, tmp_path):
    """`--replace` took it away before making the new one failed."""
    ask, records, disk, seen = saving(monkeypatch, tmp_path, running=True)
    vo.handle({"action": "prepare", **ask}, records, disk)
    monkeypatch.setattr(vo, "container_facts", lambda c: None)
    vo.handle({"action": "open", **ask}, records, disk)
    assert len(seen) == 2


# --- a start after a plan that ended between prepare and follow ------------------------------


def closed_for(monkeypatch, tmp_path, container="notes-db"):
    """A plan closed the volume for `container` and ended there (the agent died, the
    host rebooted): Podman made the container in NEW and started it at boot."""
    v, n = tree(tmp_path)
    inside = {n["."]: 0, n["db"]: 70, n["data"]: 70, n["config"]: 0}
    disk = FakeDisk(owners_in(OLD, inside))
    records = Records(tmp_path / "records")
    records.keep(v, OLD)
    facts(monkeypatch, tmp_path, m=OLD)
    ask = {"action": "prepare", "container": container, "volumes": [v.name]}
    vo.handle(ask, records, disk)
    assert closed_folder(disk, n)
    stopped: list[str] = []
    facts(monkeypatch, tmp_path, running=True, m=NEW)
    monkeypatch.setattr(vo, "stop", stopped.append)
    return v, n, inside, disk, records, stopped


def test_a_start_gives_closed_data_to_its_container_first(monkeypatch, tmp_path):
    v, n, inside, disk, records, stopped = closed_for(monkeypatch, tmp_path)
    out = vo.handle({"action": "settle", "container": "notes-db"}, records, disk)
    assert stopped == ["notes-db"], "started at boot with closed data: stopped first"
    assert out["volumes"][v.name]["left"] == 0
    assert disk.owners == owners_in(NEW, inside)
    assert disk.modes[n["."]] != 0 and records.closed(v) is None


def test_a_start_finishes_a_half_move(monkeypatch, tmp_path):
    v, n, inside, disk, records, stopped = closed_for(monkeypatch, tmp_path)
    broken = FakeDisk(disk.owners, stop_after=2)
    broken.modes = dict(disk.modes)
    facts(monkeypatch, tmp_path, m=NEW)  # the plan's follow, before the start
    with pytest.raises(Stop):
        vo.handle({"action": "follow", "container": "notes-db", "volumes": [v.name]},
                  records, broken)  # fmt: skip
    assert records.moving(v) is not None and closed_folder(broken, n)
    finish = FakeDisk(broken.owners)
    finish.modes = dict(broken.modes)
    facts(monkeypatch, tmp_path, running=True, m=NEW)  # then the host rebooted
    vo.handle({"action": "settle", "container": "notes-db"}, records, finish)
    assert stopped == ["notes-db"]
    assert finish.owners == owners_in(NEW, inside)
    assert records.moving(v) is None and records.closed(v) is None
    assert finish.modes[n["."]] != 0


def test_a_start_with_nothing_waiting_is_only_a_start(monkeypatch, tmp_path):
    v = facts(monkeypatch, tmp_path, running=True)
    stopped: list[str] = []
    monkeypatch.setattr(vo, "stop", stopped.append)
    disk = FakeDisk()
    out = vo.handle({"action": "settle", "container": "notes-db"}, Records(tmp_path / "r"), disk)
    assert out == {"volumes": {}} and stopped == [] and disk.changes == 0
    assert v.name  # the volume was mounted, it just waits for nothing


def test_data_closed_for_one_container_is_not_given_to_another(monkeypatch, tmp_path):
    """A second container of the application that mounts the same volume does not take
    it: the data waits for the container it was closed for."""
    _, n, _, disk, records, stopped = closed_for(monkeypatch, tmp_path)
    out = vo.handle({"action": "settle", "container": "notes-web"}, records, disk)
    assert out == {"volumes": {}} and stopped == [] and closed_folder(disk, n)


def test_settle_needs_an_opstend_container(monkeypatch, tmp_path):
    monkeypatch.setattr(vo, "container_facts", lambda c: None)
    with pytest.raises(Refused):
        vo.handle({"action": "settle", "container": "notes-db"}, Records(tmp_path), FakeDisk())
    facts(monkeypatch, tmp_path, app="")
    with pytest.raises(Refused):
        vo.handle({"action": "settle", "container": "notes-db"}, Records(tmp_path), FakeDisk())


class Starts(Runner):
    def __init__(self, refuse: str = "", gone: bool = False) -> None:
        self.ran: list[tuple[list[str], dict]] = []
        self.refuse, self.gone = refuse, gone

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.ran.append((argv, json.loads(input_data or b"{}")))
        if argv[-1] == "volume-owner":
            if self.gone:
                raise PermissionError("volume-owner is not allowed through the agent")
            if self.refuse:
                return Result(argv, vo.REFUSED, "", json.dumps({"refused": self.refuse}))
        return Result(argv, 0, "", "")


@pytest.mark.parametrize("how", ["start", "restart"])
def test_starting_or_restarting_an_application_settles_its_data_first(how):
    """What a person's Start and Restart, the start after a host update and the
    restart of an unhealthy application run (`actions`), through the backend."""
    from opstend.workloads.backends.podman import PodmanBackend

    runner = Starts()
    names = ["notes-egress", "notes-db", "notes-web"]
    if how == "start":
        asyncio.run(PodmanBackend().start_all(runner, names))
    else:
        asyncio.run(PodmanBackend().restart(runner, names))
    settled = [a["container"] for argv, a in runner.ran if argv[-1] == "volume-owner"]
    assert {a.get("action") for argv, a in runner.ran if argv[-1] == "volume-owner"} == {"settle"}
    assert set(settled) >= {"notes-db", "notes-web"}
    first_start = next(i for i, (argv, _) in enumerate(runner.ran) if argv[0] == "podman")
    last_settle = max(i for i, (argv, _) in enumerate(runner.ran) if argv[-1] == "volume-owner")
    assert last_settle < first_start, "data first, then the start"


def test_a_start_that_cannot_give_the_data_says_why():
    from opstend.workloads.backends.podman import PodmanBackend

    runner = Starts(refuse="unknown")
    with pytest.raises(RuntimeError):
        asyncio.run(PodmanBackend().start_all(runner, ["notes-db"]))
    assert not any(argv[0] == "podman" for argv, _ in runner.ran), "not started"


def test_an_agent_without_the_helper_just_starts():
    from opstend.workloads.backends.podman import PodmanBackend

    runner = Starts(gone=True)
    asyncio.run(PodmanBackend().start_all(runner, ["notes-db"]))
    assert ["podman", "start", "notes-db"] in [argv for argv, _ in runner.ran]


def test_an_update_stopped_by_a_reboot_leaves_the_application_failed_not_updating():
    """The node died in the middle of an update (the lab: a reboot between creating the
    container and giving it its data). The adopted job fails; the application no longer
    says "updating" but failed, with what to do (start it)."""
    from opstend.config import Config
    from opstend.core.jobs import Job, JobState, Step, StepState
    from opstend.runtime import Runtime

    async def run():
        rt = Runtime(Config(), demo=True, demo_delay=0.0)
        rt.raft.term = 2  # a new leader after the restart

        async def write(command):  # this node alone, as the leader would store it
            rt.store.put(command["kind"], command["id"], command["data"])

        rt.write = write
        rt.engine._writer = write
        doc = rt.store.get("workload", "kuma")
        rt.store.put("workload", "kuma", {**doc, "state": "updating"})
        step = Step(action="workload.update", params={"workload": "kuma"})
        step.state = StepState.RUNNING
        job = Job(title="Update kuma", category="upgrade", target="workload/kuma",
                  steps=[step], state=JobState.RUNNING, term=1)  # fmt: skip
        rt.engine.store.put("job", job.id, job)
        other = rt.store.get("workload", "entry")
        await rt._adopt_jobs()
        return rt, rt.engine.get(job.id), other

    rt, job, other = asyncio.run(run())
    assert job.state == JobState.FAILED
    after = rt.store.get("workload", "kuma")
    assert after["state"] == "failed" and "OpsTend starts it" in after["message"]
    assert after["cut_off"]["job"] == job.id
    assert rt.store.get("workload", "entry") == other, "other applications stay as they are"


# --- data an earlier OpsTend left in another range (PR 2 of #579) --------------------------


def left_behind(tmp_path, inside_root=0):
    """A volume as an OpsTend before #579 leaves it after a container was made again:
    every file in the earlier range OLD, nothing recorded; the container now runs in NEW.
    The volume's own folder has the owner the image gives its mount point."""
    v, n = tree(tmp_path)
    inside = {n["."]: inside_root, n["db"]: 70, n["data"]: 70, n["config"]: 0, n["out"]: 70}
    return v, n, inside, FakeDisk(owners_in(OLD, inside)), Records(tmp_path / "records")


def test_data_of_an_earlier_range_is_found_and_measured(tmp_path):
    v, _n, _inside, disk, _records = left_behind(tmp_path)
    found = vo.look(v, NEW, disk, (0, 0))
    assert found["lost"] is True and found["known"] is True
    assert found["files"] == 5 and found["bytes"] == 2  # data.sqlite and config, 1 byte each
    assert disk.changes == 0, "looking changes nothing"


def test_the_data_is_given_back_keeping_each_files_user_inside(tmp_path):
    v, n, inside, disk, records = left_behind(tmp_path)
    (tmp_path / "vol").chmod(0o750)
    out = vo.give_back(v, NEW, records, disk, nobody_runs, (0, 0), by="notes-db")
    assert out["left"] == 0 and disk.owners == owners_in(NEW, inside)
    assert disk.modes[n["."]] == 0o750, "the folder is open again as it was"
    assert records.owner(v) == NEW and records.closed(v) is None
    assert vo.look(v, NEW, disk, (0, 0)) == {"lost": False}


def test_the_earlier_range_is_found_from_the_owner_the_image_gives_the_mount_point(tmp_path):
    """A database image whose data folder belongs to its user 70: Podman gave the
    volume's folder that user, so the earlier range starts 70 below its owner."""
    v, _n, inside, disk, records = left_behind(tmp_path, inside_root=70)
    vo.give_back(v, NEW, records, disk, nobody_runs, (70, 70), by="notes-db")
    assert disk.owners == owners_in(NEW, inside)


def test_files_of_more_than_one_range_are_not_guessed(tmp_path):
    v, n, _inside, disk, records = left_behind(tmp_path)
    disk.owners[n["config"]] = (P + 9000, P + 9000)  # beyond one range of OLD's size
    assert vo.look(v, NEW, disk, (0, 0))["known"] is False
    before = dict(disk.owners)
    with pytest.raises(Refused) as refused:
        vo.give_back(v, NEW, records, disk, nobody_runs, (0, 0), by="notes-db")
    assert refused.value.reason == "unknown" and disk.owners == before
    assert records.owner(v) is None and records.closed(v) is None


def test_data_is_not_given_back_under_a_running_container(tmp_path):
    v, _n, _inside, disk, records = left_behind(tmp_path)
    with pytest.raises(Refused) as refused:
        vo.give_back(v, NEW, records, disk, lambda: ["notes-db"], (0, 0), by="notes-db")
    assert refused.value.reason == "in_use" and disk.changes == 0


def test_data_with_a_recorded_owner_is_left_to_the_update_path(tmp_path):
    v, _n, _inside, disk, records = left_behind(tmp_path)
    records.keep(v, OLD)
    with pytest.raises(Refused) as refused:
        vo.give_back(v, NEW, records, disk, nobody_runs, (0, 0), by="notes-db")
    assert refused.value.reason == "recorded" and disk.changes == 0


def test_data_that_is_the_containers_own_needs_nothing(tmp_path):
    v, n = tree(tmp_path)
    disk = FakeDisk(owners_in(NEW, {n["."]: 0, n["db"]: 70}))
    records = Records(tmp_path / "records")
    assert vo.look(v, NEW, disk, (0, 0)) == {"lost": False}
    assert vo.give_back(v, NEW, records, disk, nobody_runs, (0, 0), by="notes-db") == {
        "moved": 0, "left": 0,
    }  # fmt: skip
    assert disk.changes == 0


def test_look_and_give_back_are_asked_for_like_the_rest(monkeypatch, tmp_path):
    v = facts(monkeypatch, tmp_path)
    monkeypatch.setattr(vo, "mount_point_owner", lambda c, name, m: (0, 0))
    ask = {"action": "look", "container": "notes-db", "volumes": [v.name]}
    assert vo.handle(ask, Records(tmp_path / "records"), FakeDisk()) == {
        "volumes": {v.name: {"lost": False}}
    }
    facts(monkeypatch, tmp_path, owner="other")
    with pytest.raises(Refused):
        vo.handle(ask, Records(tmp_path / "records"), FakeDisk())
    monkeypatch.setattr(vo, "container_facts", lambda c: None)
    with pytest.raises(Refused):
        vo.handle({**ask, "action": "give_back"}, Records(tmp_path / "records"), FakeDisk())


def test_the_mount_points_owner_is_read_without_following_a_link(tmp_path):
    """The container's file system decides what a link in it means: on the host it
    could point anywhere. A link on the way, or at the end, reads as unknown."""
    root = tmp_path / "rootfs"
    (root / "var" / "lib" / "data").mkdir(parents=True)
    outside = tmp_path / "outside"
    (outside / "data").mkdir(parents=True)
    (root / "srv").symlink_to(outside)  # /srv -> outside the container's file system
    (root / "var" / "last").symlink_to(outside / "data")
    found = vo.owner_below(str(root), "/var/lib/data")
    assert found is not None and found.st_ino == (root / "var" / "lib" / "data").stat().st_ino
    assert vo.owner_below(str(root), "/srv/data") is None, "a link on the way is not followed"
    assert vo.owner_below(str(root), "/var/last") is None, "nor one at the end"
    assert vo.owner_below(str(root), "/var/../etc") is None
    assert vo.owner_below(str(root), "/missing/data") is None
