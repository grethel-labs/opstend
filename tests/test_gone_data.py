"""Whether an application's data is lost, or only its disk is not there (#1121)."""

import json

import pytest

from opstend import agent
from opstend.adapters.runner import Result
from opstend.workloads import gone_data, storage_mounts
from test_backups import app

ROOT = "/srv/b45/containers/volumes"


def host(tmp_path, fstab="", mounted=("/",), units=None, zfs=lambda: "", uuid="1111"):
    """A host as the command reads it: fstab, the mount table, mount units, ZFS."""
    (tmp_path / "fstab").write_text(fstab)
    lines = [
        f"{i} 0 8:{i} / {point} rw - ext4 {tmp_path}/dev{i} rw" for i, point in enumerate(mounted)
    ]
    (tmp_path / "mountinfo").write_text("\n".join(lines) + "\n")
    by_uuid = tmp_path / "by-uuid"
    by_uuid.mkdir(exist_ok=True)
    for i in range(len(mounted)):
        (tmp_path / f"dev{i}").touch()
        link = by_uuid / f"{uuid}-{i}"
        if not link.is_symlink():
            link.symlink_to(tmp_path / f"dev{i}")
    folder = tmp_path / "units"
    (folder / "local-fs.target.wants").mkdir(parents=True, exist_ok=True)
    for name, (where, enabled) in (units or {}).items():
        (folder / name).write_text(f"[Mount]\nWhat=//server/share\nWhere={where}\n")
        if enabled:
            (folder / "local-fs.target.wants" / name).symlink_to(folder / name)
    return storage_mounts.look(
        ROOT,
        fstab=str(tmp_path / "fstab"),
        mounts=str(tmp_path / "mountinfo"),
        units=str(folder),
        zfs=zfs,
        by_uuid=str(by_uuid),
    )


def test_everything_expected_is_mounted(tmp_path):
    found = host(tmp_path, "UUID=x /srv/b45 ext4 defaults 0 2\n", ("/", "/srv/b45"))
    assert found == {"state": "there", "mount": "", "id": "ext4:1111-1"}


@pytest.mark.parametrize(
    "fstab, units, zfs",
    [
        ("//nas/x /srv/b45 cifs username=a,password=secret 0 0\n", None, ""),
        ("", {"srv-b45.mount": ("/srv/b45", True)}, ""),
        ("", None, "/srv/b45\tno\ton\n"),
    ],
)
def test_an_expected_mount_that_is_not_there_is_named_and_nothing_else(tmp_path, fstab, units, zfs):
    found = host(tmp_path, fstab, ("/",), units, zfs=lambda: zfs)
    assert (found["state"], found["mount"]) == ("missing", "/srv/b45")
    assert "secret" not in json.dumps(found) and "nas" not in json.dumps(found)


def test_mounts_that_are_not_expected_say_nothing(tmp_path):
    fstab = "# old\nUUID=x /srv/b45 ext4 noauto 0 2\nUUID=y /backup ext4 defaults 0 2\n"
    units = {"srv-b45.mount": ("/srv/b45", False)}
    zfs = "/srv/b45\tno\toff\nnone\tno\ton\n"
    assert host(tmp_path, fstab, ("/",), units, zfs=lambda: zfs)["state"] == "there"


def test_what_cannot_be_read_is_unknown(tmp_path):
    def broken():
        raise OSError("zfs does not answer")

    assert host(tmp_path, zfs=broken)["state"] == "unknown"


def test_the_agent_lets_a_node_ask():
    agent.check(["/opt/opstend/current/bin/opstend", "storage-mounts"])


class Asked:
    """A host with these volumes, answering the command with `said`."""

    def __init__(self, volumes=(), said=None):
        self.volumes, self.said = set(volumes), said

    async def run(self, argv, **_):
        if argv[-1] == "storage-mounts":
            if self.said is None:  # an earlier version
                return Result(argv, 2, "", "invalid choice")
            return Result(argv, 0, json.dumps(self.said) + "\n", "")
        return Result(argv, 0 if argv[-1] in self.volumes else 1, "", "")


def said(state="there", mount="", ident="ext4:1"):
    return {"state": state, "mount": mount, "id": ident}


@pytest.mark.parametrize(
    "answer, known, kind",
    [
        (said(), "ext4:1", "lost"),
        (said(), "", "lost"),
        (said("missing", "/srv/data"), "", "disk"),
        (said(ident="ext4:2"), "ext4:1", "disk"),  # another file system than before
        (said("unknown"), "", "unknown"),
        (None, "", "unknown"),
    ],
)
async def test_data_is_only_called_lost_when_no_disk_can_explain_it(answer, known, kind):
    found = await gone_data.look(app(), Asked(said=answer), known)
    assert found.kind == kind and found.names
    if answer and answer["state"] == "missing":
        assert found.mount == "/srv/data"


async def test_data_that_is_there_is_there_and_names_its_file_system():
    w = app()
    every = [f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes]
    found = await gone_data.look(w, Asked(every, said()), "ext4:9")
    assert (found.kind, found.names, found.id) == ("there", [], "ext4:1")
