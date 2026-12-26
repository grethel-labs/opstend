"""Containers of applications that run without protection (#689): copies made by
`podman container clone`. They are found, reported with a job, and the job creates them
anew without losing anything.

Giving files to another user needs root, so the walk over a volume runs on real folders
with the calls that change owners stood in for; a real run as root is the lab test."""

import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

from opstend.actions import LiveBackend, descriptions
from opstend.adapters import linux
from opstend.adapters.runner import CommandError, Result
from opstend.agent import check as agent_check
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import NOTE
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.security import scanner
from opstend.workloads import volume_owner as vo
from opstend.workloads.volume_owner import Maps, Refused, Volume

P = vo.POOL[0]
HOST = "linux:node-b"
ORIGINAL = Maps([(0, P + 100, 1000)], [(0, P + 100, 1000)])
NOBODY = Maps([], [])


class Disk(vo.Disk):
    """Owners by inode, as root would see them: everything is root's unless said."""

    def __init__(self, owners=None, at_look=None):
        self.owners: dict[int, tuple[int, int]] = dict(owners or {})
        self.given: list[int] = []
        self.at_look = at_look

    def owner(self, info):
        if self.at_look:
            self.at_look(info)
        return self.owners.get(info.st_ino, (0, 0))

    def give(self, fd, uid, gid):
        ino = os.fstat(fd).st_ino
        self.given.append(ino)
        self.owners[ino] = (uid, gid)


def ino(path) -> int:
    return os.lstat(path).st_ino


def walk(root, disk):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        return vo.take_back(fd, ORIGINAL, disk)
    finally:
        os.close(fd)


def test_what_the_copy_wrote_goes_to_the_originals_users_and_nothing_else(tmp_path):
    root, outside = tmp_path / "vol", tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("host")
    (root / "closed").mkdir(parents=True)
    (root / "closed").chmod(0o700)
    (root / "closed" / "new").write_text("1")
    (root / "file").write_text("2")
    (root / "file").chmod(0o6644)
    (root / "own").write_text("3")
    (root / "user").write_text("4")
    (root / "far").write_text("5")
    (root / "twice").write_text("6")
    os.link(root / "twice", root / "again")
    os.mkfifo(root / "pipe")
    os.symlink(outside, root / "way-out")
    disk = Disk({ino(root / "own"): (P + 100, P + 100), ino(root / "user"): (999, 999),
                 ino(root / "far"): (5000, 5000)})  # fmt: skip

    moved, left = walk(root, disk)

    assert moved == 6  # the folder, closed, closed/new, file, user, the link itself
    assert disk.owners[ino(root / "file")] == (P + 100, P + 100)
    assert disk.owners[ino(root / "closed" / "new")] == (P + 100, P + 100)
    assert disk.owners[ino(root / "user")] == (P + 1099, P + 1099)
    assert disk.owners[ino(root / "way-out")] == (P + 100, P + 100)  # the link, not its target
    assert ino(outside) not in disk.given and ino(outside / "secret") not in disk.given
    assert disk.owners[ino(root)] == (P + 100, P + 100)
    assert ino(root / "own") not in disk.given
    assert stat.S_IMODE((root / "file").stat().st_mode) == 0o644
    assert {(x["path"], x["why"]) for x in left} == {
        ("again", "linked"), ("twice", "linked"), ("pipe", "special"), ("far", "range")
    }  # fmt: skip

    disk.given.clear()
    assert walk(root, disk)[0] == 0 and disk.given == []  # a second run changes nothing


@pytest.mark.parametrize("when", ["before it is opened", "after it was opened"])
def test_the_running_original_cannot_lead_the_walk_out_of_the_volume(tmp_path, when):
    root, outside = tmp_path / "vol", tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("host")
    (root / "a").mkdir(parents=True)
    (root / "a" / "b").mkdir()
    (root / "a" / "b" / "mine").write_text("1")
    watched = ino(root / "a" / "b")
    listed = ino(root / "a")

    def swap(info):
        hit = listed if when == "before it is opened" else watched
        if info.st_ino == hit and not (tmp_path / "moved").exists():
            os.rename(root / "a" / "b", tmp_path / "moved")
            os.symlink(outside, root / "a" / "b")

    disk = Disk(at_look=swap)
    walk(root, disk)
    assert ino(outside) not in disk.given and ino(outside / "secret") not in disk.given


def test_set_id_and_mount_are_read_from_the_descriptor(tmp_path):
    file = tmp_path / "f"
    file.write_text("x")
    file.chmod(0o4755)
    fd = os.open(file, os.O_PATH)
    try:
        real = vo.Disk()
        real.give(fd, os.getuid(), os.getgid())
        real.disarm(fd, os.fstat(fd).st_mode)
        assert stat.S_IMODE(file.stat().st_mode) == 0o755
        assert real.mount(fd).isdigit()
    finally:
        os.close(fd)


def facts(monkeypatch, tmp_path, **copy):
    folder = tmp_path / "vol"
    folder.mkdir()
    (folder / "f").write_text("x")
    theirs = {"app": "notes", "running": False, "maps": NOBODY,
              "mounts": {"opstend-notes-data", "data"}, **copy}  # fmt: skip
    both = {
        "notes-db": ("notes", True, ORIGINAL, {"opstend-notes-data", "data"}),
        "aside": (theirs["app"], theirs["running"], theirs["maps"], theirs["mounts"]),
    }
    monkeypatch.setattr(vo, "container_facts", both.get)
    asked: list[str] = []

    def volume_facts(name):
        asked.append(name)
        return "notes", Volume(name, str(folder), "")

    monkeypatch.setattr(vo, "volume_facts", volume_facts)
    return folder, asked


ASK = {"action": "reclaim", "container": "notes-db", "copy": "aside"}


def test_only_the_applications_own_shared_volumes_are_touched(monkeypatch, tmp_path):
    folder, asked = facts(monkeypatch, tmp_path)
    disk = Disk()
    said = vo.handle({**ASK, "volumes": ["/etc"], "base": 0}, disk=disk)
    assert said == {"moved": 2, "left": [], "more": 0, "skipped": ["data"]}
    assert asked == ["opstend-notes-data"]
    assert disk.owners[ino(folder / "f")] == (P + 100, P + 100)


@pytest.mark.parametrize(
    "copy, reason",
    [
        ({"app": "other"}, "copy_other"),
        ({"app": ""}, "copy_other"),
        ({"running": True}, "copy_runs"),
        ({"maps": Maps([(0, P, 10)], [(0, P, 10)])}, "copy_mapped"),
    ],
)
def test_a_copy_that_is_not_one_without_protection_is_refused(monkeypatch, tmp_path, copy, reason):
    facts(monkeypatch, tmp_path, **copy)
    disk = Disk()
    with pytest.raises(Refused) as refused:
        vo.handle(ASK, disk=disk)
    assert refused.value.reason == reason
    assert disk.given == []


def test_an_original_without_a_range_of_its_own_gives_nothing(monkeypatch):
    monkeypatch.setattr(vo, "container_facts", lambda c: ("notes", False, NOBODY, set()))
    with pytest.raises(Refused) as refused:
        vo.handle(ASK, disk=Disk())
    assert refused.value.reason == "no_range"


# --- the host --------------------------------------------------------------------------

HARD = ["--cap-drop=ALL", "--userns=auto", "--security-opt=no-new-privileges"]
MADE = ["podman", "run", "-d", "--name", "app", "--label", "opstend.workload=notes", *HARD,
        "--volume=opstend-notes-data:/data", "docker.io/library/alpine:3"]  # fmt: skip
IDS = {"UidMap": [f"0:{P}:1024"], "GidMap": [f"0:{P}:1024"]}


class Podman:
    """An original `app` and its clone `app-copy`, which carries the original's command."""

    def __init__(self, fail="", original=True, agent_knows=True) -> None:
        self.calls: list[list[str]] = []
        self.fail, self.agent_knows = fail, agent_knows
        self.containers = {"app-copy": {"ids": None, "running": True}}
        if original:
            self.containers["app"] = {"ids": IDS, "running": True}

    async def run(self, argv, check=True, **kw):
        agent_check(argv)
        self.calls.append(argv)
        code, out, err = 0, "", ""
        verb = argv[1]
        if verb == "ps":
            out = "\n".join(self.containers)
        elif argv[1:3] == ["container", "inspect"]:
            form, names = argv[4], argv[5:]
            lines = []
            for n in names:
                c = self.containers[n]
                if "dropped" in form:
                    safe = c["ids"] is not None
                    lines.append({"name": n, "command": MADE, "ids": c["ids"],
                                  "userns": "private" if safe else "",
                                  "security": ["no-new-privileges"] if safe else [],
                                  "dropped": ["CAP_CHOWN"] if safe else []})  # fmt: skip
                else:
                    lines.append(
                        {
                            "id": "f" * 64,
                            "command": MADE,
                            "networks": {},
                            "restart": "",
                            "ids": c["ids"],
                            "running": c["running"],
                        }
                    )
            out = "\n".join(json.dumps(x) for x in lines)
        elif verb == "rename":
            if not self.agent_knows:
                raise PermissionError("podman rename is not allowed through the agent")
            self.containers[argv[3]] = self.containers.pop(argv[2])
        elif verb in ("stop", "start"):
            self.containers[argv[2]]["running"] = verb == "start" and not (
                self.fail == "start" and self.containers[argv[2]]["ids"] == "new"
            )
        elif verb == "volume-owner":
            if self.fail == "owner":
                code, err = 1, '{"refused": "request"}'
            elif self.fail.startswith("copy_"):
                code, err = 1, json.dumps({"refused": self.fail})
            elif self.fail == "files":
                code, err = 1, '{"refused": "failed", "why": "disk"}'
            else:
                left = [{"path": "opstend-notes-data/pipe", "why": "special"}]
                out = json.dumps({"moved": 3, "left": left if self.fail == "left" else []})
        elif verb == "create":
            assert any("idmap=uids=@" in a for a in argv)  # the original's users
            if self.fail == "create":
                raise CommandError(argv, 125, "no space")
            self.containers[argv[argv.index("--name") + 1]] = {"ids": "new", "running": False}
        elif verb == "rm":
            self.containers.pop(argv[-1])
        return Result(argv, code, out, err)


def machine(podman):
    host = linux.Linux(HOST, "10.0.0.5", podman)  # type: ignore[arg-type]
    host.settle_seconds = 0
    return host


async def test_only_containers_without_protection_are_listed():
    found = await machine(Podman()).unprotected_containers()
    assert found == [linux.Unprotected("app-copy", "app", True)]
    found = await machine(Podman(original=False)).unprotected_containers()
    assert found == [linux.Unprotected("app-copy", "app", False)]


async def test_a_copy_is_created_anew_while_the_original_keeps_running():
    podman = Podman()
    assert (await machine(podman).protect_copy("app-copy"))["moved"] == 3
    assert set(podman.containers) == {"app", "app-copy"}
    assert podman.containers["app-copy"] == {"ids": "new", "running": True}
    assert podman.containers["app"] == {"ids": IDS, "running": True}
    assert not any(c[1] in ("stop", "rename", "rm") and "app" in c[2:] for c in podman.calls
                   if c[1] != "rename")  # fmt: skip


async def test_a_stopped_copy_stays_stopped():
    podman = Podman()
    podman.containers["app-copy"]["running"] = False
    await machine(podman).protect_copy("app-copy")
    assert podman.containers["app-copy"] == {"ids": "new", "running": False}
    assert not any(c[1] in ("start", "stop") for c in podman.calls)


@pytest.mark.parametrize(
    "fail, said",
    [
        ("owner", "has to be updated first"),
        ("copy_runs", "still runs"),
        ("copy_mapped", "user range of its own"),
        ("copy_other", "same application"),
        ("files", "the old copy is back"),
        ("create", "no space"),
        ("start", "stopped right after its start"),
    ],
)
async def test_a_step_that_fails_brings_the_old_copy_back(fail, said):
    podman = Podman(fail=fail)
    with pytest.raises(RuntimeError, match=said):
        await machine(podman).protect_copy("app-copy")
    assert set(podman.containers) == {"app", "app-copy"}
    assert podman.containers["app-copy"] == {"ids": None, "running": True}


async def test_an_older_agent_changes_nothing_and_says_to_update():
    podman = Podman(agent_knows=False)
    with pytest.raises(RuntimeError, match="has to be updated first"):
        await machine(podman).protect_copy("app-copy")
    assert not any(c[1] in ("stop", "rm", "create") for c in podman.calls)


async def test_a_copy_without_its_original_is_only_removed():
    podman = Podman(original=False)
    with pytest.raises(RuntimeError, match="its original app is gone"):
        await machine(podman).protect_copy("app-copy")
    await machine(podman).remove_copy("app-copy")
    assert podman.containers == {}
    assert not any(c[1] == "volume" for c in podman.calls)


async def test_a_protected_container_is_never_removed():
    podman = Podman()
    with pytest.raises(RuntimeError, match="is not a copy without protection"):
        await machine(podman).remove_copy("app")
    assert "app" in podman.containers


# --- finding and job -------------------------------------------------------------------


def test_every_finding_comes_with_the_job_that_can_be_done():
    items = [
        linux.Unprotected("a", "x", True),
        linux.Unprotected("b", "y", False),
        linux.Unprotected("c", "", False),
    ]
    again, gone, hand = scanner.unprotected_findings(HOST, items)
    assert (again.action, again.params) == ("container.protect", {"host": HOST, "name": "a"})
    assert gone.action == "container.remove_unprotected" and "volumes stay" in str(
        gone.recommendation
    )
    assert hand.action == "" and hand.params == {}
    assert len({again.id, gone.id, hand.id}) == 3


async def test_volumes_nobody_touched_are_named_before_and_after(monkeypatch):
    effect = descriptions(Store())["container.protect"][1]({"host": HOST, "name": "app-copy"})
    assert "Other volumes stay as they are" in str(effect)
    machine_ = machine(Podman())

    async def done_without_them(name):
        return {"moved": 0, "left": [], "skipped": ["notesdata"]}

    monkeypatch.setattr(machine_, "protect_copy", done_without_them)
    backend = LiveBackend(Store(), {}, {}, {HOST: machine_})
    done = await backend._call("container.protect", {"host": HOST, "name": "app-copy"})
    assert "did not make them for this application: notesdata." in str(done[NOTE])


async def test_the_job_says_what_it_did_and_what_it_left():
    backend = LiveBackend(Store(), {}, {}, {HOST: machine(Podman())})
    done = await backend._call("container.protect", {"host": HOST, "name": "app-copy"})
    assert "3 files got a new owner" in str(done[NOTE])
    backend = LiveBackend(Store(), {}, {}, {HOST: machine(Podman(fail="left"))})
    done = await backend._call("container.protect", {"host": HOST, "name": "app-copy"})
    assert "opstend-notes-data/pipe (it is a device, socket or pipe)" in str(done[NOTE])


def test_the_job_has_a_short_title_and_says_the_rest_as_its_effect():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        session = client.get("/api/session", headers={"accept-language": "en"}).json()
        client.headers["x-csrf-token"] = session["csrf"]
        [found] = scanner.unprotected_findings(
            "linux:nuc-c", [linux.Unprotected("web-copy", "web", True)]
        )
        rt.store.put("finding", found.id, found.model_dump(mode="json"))
        job = client.post(f"/api/security/findings/{found.id}/fix").json()
        assert job["title"] == "Create the copy web-copy anew with protection"
        assert "Its original keeps running" in job["steps"][0]["effect"]
        assert job["state"] == "awaiting_approval"
