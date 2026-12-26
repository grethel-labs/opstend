"""A copy without protection whose original is gone is created anew, with its data (#876).

A stand-in Podman holds the containers; `volume_owner` and `protect_orphan` run for real
on real folders, with the calls that change owners stood in for (`FakeDisk`)."""

import json
import os
import stat
from pathlib import Path

import pytest

from opstend import agent_rules
from opstend.actions import LiveBackend
from opstend.adapters import linux
from opstend.adapters.runner import Result
from opstend.agent import check as agent_check
from opstend.core.jobs import TookBack
from opstend.core.store import Store
from opstend.security import scanner
from opstend.workloads import volume_adopt
from opstend.workloads import volume_owner as vo
from opstend.workloads.volume_owner import Records, Volume
from test_volume_owner import FakeDisk, Stop, ino

P = vo.POOL[0]
OLD = P + 1000  # the gone original's range
VOLUME = "opstend-notes-data"
IMAGE = "docker.io/library/notes:1"


def command(name, extra=()):
    return [
        "/usr/bin/podman", "create", "--name", name, "--label", "opstend.workload=notes",
        "--userns=auto", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--restart=always", "-v", f"{VOLUME}:/data", *extra, IMAGE,
    ]  # fmt: skip


class World:
    """Two copies of a gone container, sharing a volume."""

    def __init__(self, tmp_path: Path):
        folder = tmp_path / "vol"
        (folder / "sub").mkdir(parents=True)
        for name in ("root", "user", "old", "sub/deep"):
            (folder / name).write_text(name)
        self.folder = folder
        self.disk = FakeDisk(
            {
                ino(folder): (0, 0),
                ino(folder / "sub"): (0, 0),
                ino(folder / "root"): (0, 0),
                ino(folder / "user"): (1000, 1000),
                ino(folder / "sub" / "deep"): (1000, 1000),
                ino(folder / "old"): (OLD + 33, OLD + 33),
            }
        )
        (folder / "root").chmod(0o4755)
        self.records = Records(tmp_path / "records")
        # The record the original left.
        self.records.keep(self.volume(), vo.Maps([(0, OLD, 65536)], [(0, OLD, 65536)]))
        self.containers = {
            name: {
                "command": command("notes"), "running": True, "ids": {}, "restart": "always",
                "labels": {"opstend.workload": "notes"},
            }
            for name in ("notes-a", "notes-b")
        }  # fmt: skip
        self.next = P + 200_000
        self.calls: list[list[str]] = []
        self.old_podman = False  # 4.9: no `podman update --restart`
        self.old_version = "4.9.3"
        self.fail: dict[str, str] = {}  # first words of a command -> its error

    def volume(self) -> Volume:
        return Volume(VOLUME, str(self.folder), "2026-12-22T08:00:00Z")

    def state(self):
        return {
            str(p.relative_to(self.folder)): (
                self.disk.owners.get(ino(p)),
                self.disk.modes.get(ino(p)),
            )
            for p in [self.folder, *sorted(self.folder.rglob("*"))]
        }

    # --- what volume-owner reads ------------------------------------------------

    def inspect(self, name):
        c = self.containers.get(name)
        if c is None:
            return None
        return [
            {
                "Config": {"Labels": c["labels"], "CreateCommand": c["command"]},
                "State": {"Running": c["running"]},
                "HostConfig": {"IDMappings": c["ids"]},
                "Mounts": [{"Type": "volume", "Name": VOLUME, "Destination": "/data"}],
            }
        ]

    def podman(self, *args):
        if args[:2] == ("container", "inspect"):
            return self.inspect(args[-1])
        if args[0] == "ps":
            return [{"Names": [n]} for n in self.containers]
        raise AssertionError(args)

    # --- what OpsTend runs --------------------------------------------------------

    async def run(self, argv, **kwargs):
        argv = list(argv)
        self.calls.append(argv)
        agent_check(argv)
        for start, error in self.fail.items():
            if " ".join(argv).startswith(start):
                return Result(argv, 125, "", error)
        if argv[0].endswith("opstend"):
            try:
                said = vo.handle(json.loads(kwargs["input_data"]), self.records, self.disk)
            except vo.Refused as exc:
                return Result(argv, 3, "", json.dumps({"refused": exc.reason, **exc.details}))
            return Result(argv, 0, json.dumps(said), "")
        verb = argv[1]
        if verb == "--version":
            return Result(
                argv, 0, f"podman version {self.old_version if self.old_podman else '5.4.2'}\n", ""
            )
        if verb == "ps":
            names = [n for n in self.containers]
            return Result(argv, 0, "\n".join(names), "")
        if verb == "container" and argv[-1] == "probe":
            return Result(argv, 0, json.dumps(self.containers["probe"]["ids"]), "")
        if verb == "container":
            look = argv[argv.index("--format") + 1]
            names = argv[argv.index("--format") + 2 :]
            lines = []
            for name in names:
                c = self.containers.get(name)
                if c is None:
                    return Result(argv, 125, "\n".join(lines), f"no such container {name}")
                said = {
                    "id": name, "name": name, "command": c["command"], "networks": {},
                    "restart": c["restart"], "ids": c["ids"], "running": c["running"],
                    "userns": "", "labels": c["labels"],
                    "security": ["no-new-privileges"] if c["ids"] else [],
                    "dropped": ["ALL"] if c["ids"] else [],
                }  # fmt: skip
                assert "{{json .Name}}" in look or "running" in look
                lines.append(json.dumps(said))
            return Result(argv, 0, "\n".join(lines), "")
        name = argv[-1]
        if verb == "rename":
            self.containers[argv[3]] = self.containers.pop(argv[2])
        elif verb == "create" and argv[-1] == "true":
            ids = [f"0:{self.next}:65536"]
            self.containers["probe"] = {"ids": {"UidMap": ids, "GidMap": ids}}
            return Result(argv, 0, "probe\n", "")
        elif verb == "create":
            name = argv[argv.index("--name") + 1]
            labels = dict(argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--label")
            restart = next(a.split("=")[1] for a in argv if a.startswith("--restart="))
            ids = [
                argv[argv.index("--uidmap") + 1] if "--uidmap" in argv else f"0:{self.next}:65536"
            ]
            self.next += 100_000
            self.containers[name] = {
                "command": argv, "running": False, "restart": restart, "labels": labels,
                "ids": {"UidMap": ids, "GidMap": ids},
            }  # fmt: skip
        elif verb in ("start", "stop"):
            self.containers[name]["running"] = verb == "start"
        elif verb == "update":
            if self.old_podman:
                return Result(argv, 125, "", "Error: unknown flag: --restart")
            self.containers[name]["restart"] = argv[2].split("=")[1]
        elif verb == "rm":
            self.containers.pop(name, None)
        else:
            raise AssertionError(argv)
        return Result(argv, 0, "", "")


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)

    class Ids:  # the host's ranges for containers, not those of the machine testing
        def ranges(self, path):
            return [(vo.POOL[0], 2147483648)]

    monkeypatch.setattr(agent_rules, "SUBIDS", Ids())
    monkeypatch.setattr(volume_adopt, "_podman", w.podman)
    monkeypatch.setattr(volume_adopt, "volume_facts", lambda name: ("notes", w.volume()))
    monkeypatch.setattr(volume_adopt, "mount_point_owner", lambda *a: (0, 0))
    return w


def machine(world) -> linux.Linux:
    m = linux.Linux("linux:node-b", "192.0.2.1", world)
    m.settle_seconds = 0
    return m


async def found(world):
    return await machine(world).unprotected_containers()


def new_base(world, name="notes-a") -> int:
    return int(world.containers[name]["ids"]["UidMap"][0].split(":")[1])


def moved_as_expected(world):
    new, owners = new_base(world), {k: v[0] for k, v in world.state().items()}
    assert owners == {
        ".": (new, new), "sub": (new, new), "root": (new, new),
        "user": (new + 1000, new + 1000), "sub/deep": (new + 1000, new + 1000),
        "old": (new + 33, new + 33),
    }  # fmt: skip
    # The volume's folder was closed during the move and has its mode again.
    assert world.disk.modes[ino(world.folder)] == stat.S_IMODE(os.stat(world.folder).st_mode)
    assert world.records.owner(world.volume()).uid[0][1] == new
    assert world.records.closed(world.volume()) is None
    assert world.records.adopting(world.volume()) is None


async def test_both_copies_are_created_anew_and_the_data_moves_with_them(world):
    items = await found(world)
    assert [(i.name, i.members, i.volumes, i.blocked) for i in items] == [
        ("notes-a", ("notes-a", "notes-b"), (VOLUME,), ""),
        ("notes-b", ("notes-a", "notes-b"), (VOLUME,), ""),
    ]
    [finding, _] = scanner.unprotected_findings("linux:node-b", items)
    assert (finding.action, finding.other_action) == (
        "container.adopt",
        "container.remove_unprotected",
    )
    await machine(world).adopt_copy("notes-a", ["notes-a", "notes-b"])
    assert sorted(world.containers) == ["notes-a", "notes-b"]
    for c in world.containers.values():
        assert c["running"] and c["restart"] == "always" and c["ids"]
    moved_as_expected(world)
    # The second copy sees the volume through the first one's range.
    mount = next(a for a in world.containers["notes-b"]["command"] if a.startswith(VOLUME))
    assert f"idmap=uids=@{new_base(world)}-0-65536" in mount
    assert world.disk.modes[ino(world.folder / "root")] == 0o755, "host root's set-user-ID"
    made = [c for c in world.calls if c[1:2] == ["create"]]
    assert all("--restart=no" in c and "--userns=auto:size=65536" in c for c in made)


async def test_a_move_that_cannot_be_put_back_says_so_and_keeps_the_data_closed(world):
    world.disk.stop_after = 4  # the helper dies in the middle of the list, and again
    with pytest.raises(RuntimeError, match="not everything could be put back"):
        await machine(world).adopt_copy("notes-a", [])
    assert world.records.adopting(world.volume()) is not None
    assert world.disk.modes[ino(world.folder)] == 0


async def test_the_data_is_as_before_after_going_back(world):
    before = world.state()
    original = volume_adopt.apply

    def half(root, plan, disk, **how):
        original(root, dict(list(plan.items())[:3]), disk)
        raise vo.Refused("changed", path="x")

    volume_adopt.apply = half
    try:
        calls = []

        def once(root, plan, disk, **how):
            calls.append(1)
            if len(calls) == 1:
                return half(root, plan, disk)
            return original(root, plan, disk, **how)

        volume_adopt.apply = once
        with pytest.raises(TookBack, match="back as it was"):
            await machine(world).adopt_copy("notes-a", [])
    finally:
        volume_adopt.apply = original
    after = world.state()
    assert {k: v[0] for k, v in after.items()} == {k: v[0] for k, v in before.items()}
    assert world.disk.modes[ino(world.folder / "root")] == 0o4755
    assert world.records.adopting(world.volume()) is None
    assert world.records.closed(world.volume()) is None
    for c in world.containers.values():
        assert c["running"] and c["restart"] == "always" and not c["ids"]


async def test_an_interrupted_move_is_offered_to_be_finished_and_finishes(world):
    world.disk.stop_after = 4
    original = volume_adopt.back
    volume_adopt.ACTIONS["adopt_back"] = lambda *a: (_ for _ in ()).throw(Stop())
    try:
        with pytest.raises(RuntimeError):  # as if the host went down: nothing was put back
            await machine(world).adopt_copy("notes-a", [])
    finally:
        volume_adopt.ACTIONS["adopt_back"] = original
    world.disk.stop_after = None
    assert world.records.adopting(world.volume()) is not None
    assert os.stat(world.folder)  # closed for containers: root only
    assert world.disk.owners[ino(world.folder)] == (0, 0)
    assert world.disk.modes[ino(world.folder)] == 0
    items = await found(world)
    assert sorted(i.name for i in items) == ["notes-a-opstend-aside", "notes-b-opstend-aside"]
    assert all(i.unfinished for i in items)
    finding = scanner.unprotected_findings("linux:node-b", items)[0]
    assert (finding.action, finding.other_action, finding.params["name"]) == (
        "container.adopt",
        "",
        "notes-a",
    )
    # A start in between is refused: the data is half moved.
    with pytest.raises(vo.Refused, match="adopting"):
        vo.follow(
            world.volume(), vo.Maps.parse(world.containers["notes-a"]["ids"] and
            {"uid": world.containers["notes-a"]["ids"]["UidMap"],
             "gid": world.containers["notes-a"]["ids"]["GidMap"]}),
            world.records, world.disk, lambda: [],
        )  # fmt: skip
    # An old copy somebody started again is not touched.
    world.containers["notes-a-opstend-aside"]["running"] = True
    half = world.state()
    with pytest.raises(RuntimeError, match="Stop it"):
        await machine(world).adopt_copy("notes-a", [])
    assert world.state() == half
    world.containers["notes-a-opstend-aside"]["running"] = False
    await machine(world).adopt_copy("notes-a", ["notes-a", "notes-b"])
    assert sorted(world.containers) == ["notes-a", "notes-b"]
    moved_as_expected(world)


async def test_a_stopped_copy_stays_stopped_when_no_new_one_can_be_created(world):
    del world.containers["notes-b"]
    world.containers["notes-a"]["running"] = False
    world.fail["podman create"] = "Error: no space left on device"
    with pytest.raises(RuntimeError, match="back as it was"):
        await machine(world).adopt_copy("notes-a", [])
    assert sorted(world.containers) == ["notes-a"]
    assert not world.containers["notes-a"]["running"]
    assert not [c for c in world.calls if c[1:2] == ["start"]]


def test_a_volume_is_told_apart_from_one_whose_name_starts_like_it():
    maps = vo.Maps([(0, OLD, 65536)], [(0, OLD, 65536)])
    seen = f"/data:idmap=uids=@{OLD}-0-65536;gids=@{OLD}-0-65536"
    wanted = f"idmap=uids=@{OLD}-0-65536;gids=@{OLD}-0-65536"
    for name, expected in ((VOLUME, True), (f"{VOLUME}2", False)):
        for command_ in (
            ["-v", f"{name}:{seen}"],
            [f"--volume={name}:{seen}"],
            ["--mount", f"type=volume,source={name},target=/data,{wanted}"],
            [f"--mount=type=volume,src={name},target=/data,{wanted}"],
        ):
            assert volume_adopt._sees(command_, VOLUME, maps, []) is expected, command_
    own = [(0, P, 65536)]
    spelled = f"/data:idmap=uids={OLD}-{P}-65536;gids={OLD}-{P}-65536"
    assert volume_adopt._sees(["-v", f"{VOLUME}:{spelled}"], VOLUME, maps, own)
    assert not volume_adopt._sees(["-v", f"{VOLUME}:{spelled}"], VOLUME, maps, [(0, P + 1, 65536)])


async def test_podman_4_creates_a_single_copy_anew(world):
    """No `podman update --restart` there: the new container gets its policy at once."""
    world.old_podman = True
    del world.containers["notes-b"]
    await machine(world).adopt_copy("notes-a", [])
    [copy] = world.containers.values()
    assert copy["running"] and copy["restart"] == "always" and copy["ids"]
    moved_as_expected(world)


@pytest.mark.parametrize("version", ["4.3.1", "4.9.3"])
async def test_podman_4_creates_several_copies_anew_with_ranges_written_out(world, version):
    world.old_podman, world.old_version = True, version
    await machine(world).adopt_copy("notes-a", ["notes-a", "notes-b"])
    assert sorted(world.containers) == ["notes-a", "notes-b"]
    moved_as_expected(world)
    owner, own = new_base(world), new_base(world, "notes-b")
    further = world.containers["notes-b"]["command"]
    mount = next(a for a in further if a.startswith(VOLUME))
    assert f"idmap=uids={owner}-{own}-65536" in mount
    assert further[further.index("--uidmap") + 1] == f"0:{own}:65536"
    assert not any(a.startswith("--userns") for a in further)


async def test_podman_before_4_3_leaves_several_copies_alone(world):
    world.old_podman, world.old_version = True, "4.2.0"
    before = world.state()
    items = await found(world)
    assert "4.2.0" in items[0].blocked
    with pytest.raises(RuntimeError, match="different user ranges"):
        await machine(world).adopt_copy("notes-a", [])
    assert world.state() == before and sorted(world.containers) == ["notes-a", "notes-b"]


async def test_a_new_copy_that_does_not_start_keeps_the_old_ones(world):
    world.fail["podman start notes-a"] = "crun: exec format error"
    with pytest.raises(RuntimeError, match="do not start it"):
        await machine(world).adopt_copy("notes-a", [])
    assert "notes-a-opstend-aside" in world.containers and "notes-a" in world.containers
    moved_as_expected(world)
    world.fail.clear()
    await machine(world).adopt_copy("notes-a", [])
    assert sorted(world.containers) == ["notes-a", "notes-b"]


@pytest.mark.parametrize("why", ["unknown", "stranger", "host"])
async def test_what_cannot_be_told_or_taken_along_leaves_everything_as_it_is(world, why):
    if why == "unknown":
        world.records.forget(VOLUME)  # and the folder is the host's: whose was "old"?
    elif why == "stranger":
        world.containers["mine"] = {**world.containers["notes-b"], "labels": {}}
    else:
        world.containers["notes-b"]["command"] = command("notes", ["-v", "/etc:/host"])
    before, names = world.state(), sorted(world.containers)
    items = await found(world)
    assert items[0].blocked
    finding = scanner.unprotected_findings("linux:node-b", items)[0]
    assert finding.action == "container.remove_unprotected" and items[0].blocked in finding.detail
    with pytest.raises(RuntimeError):
        await machine(world).adopt_copy("notes-a", [])
    assert world.state() == before and sorted(world.containers) == names
    assert not any(c[1] in ("rename", "create", "stop") for c in world.calls if c[0] == "podman")


async def test_the_folder_says_whose_files_were_when_there_is_no_record(world):
    world.records.forget(VOLUME)
    world.disk.owners[ino(world.folder)] = (OLD, OLD)
    await machine(world).adopt_copy("notes-a", [])
    moved_as_expected(world)


async def test_other_containers_than_approved_stop_the_job(world):
    with pytest.raises(RuntimeError, match="than when the job was approved"):
        await machine(world).adopt_copy("notes-a", ["notes-a"])
    assert sorted(world.containers) == ["notes-a", "notes-b"]


async def test_the_job_names_the_commands_to_back_the_volumes_up():
    backend = LiveBackend(Store(), {}, {}, {})
    from opstend.actions import descriptions

    _category, say = descriptions(Store())["container.adopt"]
    said = str(say({"host": "h", "name": "notes-a", "members": "notes-a notes-b",
                    "volumes": VOLUME}))  # fmt: skip
    assert f"podman volume export {VOLUME} --output {VOLUME}.tar" in said
    assert backend is not None
