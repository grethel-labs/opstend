"""Whether an application's data is lost, or only its disk is not there (#1121)."""

import json

import pytest

from opstend import agent
from opstend.adapters.runner import Result
from opstend.core.jobs import Untouched, _waits_for_a_person
from opstend.core.store import Store
from opstend.workloads import gone_data, storage_mounts
from test_backups import app

ROOT = "/srv/b45/containers/volumes"


def host(tmp_path, fstab="", mounted=("/",), units=None, zfs=lambda: "", uuid="1111", machine="m1"):
    """A host as the command reads it: fstab, the mount table, mount units, ZFS."""
    (tmp_path / "fstab").write_text(fstab)
    (tmp_path / "machine-id").write_text(machine + "\n")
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
        machine=str(tmp_path / "machine-id"),
    )


def test_everything_expected_is_mounted(tmp_path):
    found = host(tmp_path, "UUID=x /srv/b45 ext4 defaults 0 2\n", ("/", "/srv/b45"))
    assert (found["state"], found["mount"]) == ("there", "")
    machine, _, disk = found["id"].partition(" ")
    assert disk == "ext4:1111-1" and machine and "m1" not in machine


def test_another_machine_is_told_apart_from_another_disk(tmp_path):
    one, two = host(tmp_path, machine="m1")["id"], host(tmp_path, machine="m2")["id"]
    assert one.split()[0] != two.split()[0] and one.split()[1] == two.split()[1]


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

    def __init__(self, volumes=(), said=None, running=(), broken=0):
        self.volumes, self.said = set(volumes), said
        self.running, self.broken = list(running), broken

    async def run(self, argv, **_):
        if argv[-1] == "storage-mounts":
            if self.said is None:  # an earlier version
                return Result(argv, 2, "", "invalid choice")
            return Result(argv, 0, json.dumps(self.said) + "\n", "")
        if self.broken:  # podman itself fails: locked storage, a broken configuration
            return Result(argv, self.broken, "", "failed to obtain podman configuration")
        if argv[1] == "inspect":  # one line per container that exists
            lines = [f"{n}\ttrue\trunning\t0\t{{}}\t" for n in self.running if n in argv]
            return Result(argv, 0, "\n".join(lines), "")
        return Result(argv, 0 if argv[-1] in self.volumes else 1, "", "")


def said(state="there", mount="", ident="ext4:1"):
    return {"state": state, "mount": mount, "id": ident}


@pytest.mark.parametrize(
    "answer, known, kind",
    [
        (said(), "ext4:1", "lost"),
        (said(), "", "lost"),
        (said("missing", "/srv/data"), "", "disk"),
        (said(ident="m ext4:2"), "m ext4:1", "disk"),  # another file system than before
        (said(ident="n ext4:2"), "m ext4:1", "lost"),  # another machine: a replacement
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


def plain(**changes):
    """An application whose only volume is never backed up, as a downloaded mirror."""
    w = app(**changes)
    for service in w.services:
        for volume in service.volumes:
            volume.backup = False
    return w


def fleet(*apps):
    store = Store()
    for w in apps:
        store.put("workload", w.id, w.model_dump(mode="json"))
    return store


async def surveyed(store, runner, busy=(), rounds=2, seen=None):
    async def save(doc):
        store.put("workload", doc["id"], doc)

    seen = {} if seen is None else seen
    for _ in range(rounds):
        await gone_data.survey(store, save, lambda _host: runner, set(busy), seen)
    return store.get("workload", "notes")


def installed(w=None, **changes):
    w = w or plain()
    return w.model_copy(
        update={"has_data": True, "state": "running", "host_id": "linux:a"} | changes
    )


async def test_lost_data_is_noted_once_and_taken_back_when_it_is_there_again():
    store = fleet(installed())
    doc = await surveyed(store, Asked(said=said()))
    assert doc["state"] == "failed" and doc["data_gone"]["kind"] == "lost"
    assert "no backup" in doc["message"]
    w = plain()
    every = [f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes]
    doc = await surveyed(store, Asked(every, said()))
    assert doc["state"] == "running" and not doc.get("data_gone") and not doc["message"]
    assert doc["storage_id"] == "ext4:1"


async def test_a_missing_disk_is_never_called_lost():
    doc = await surveyed(fleet(installed()), Asked(said=said("missing", "/srv/data")))
    assert doc["data_gone"]["kind"] == "disk" and "/srv/data" in doc["message"]
    assert "lost" not in doc["message"]


@pytest.mark.parametrize("why", ["unknown", "busy", "no data yet"])
async def test_nothing_is_said_without_being_sure(why):
    w = installed(has_data=why != "no data yet")
    store = fleet(w)
    answer = said("unknown") if why == "unknown" else said()
    doc = await surveyed(store, Asked(said=answer), busy=[w.id] if why == "busy" else [])
    assert doc["state"] == "running" and not doc.get("data_gone")


@pytest.mark.parametrize(
    "action, params, refused",
    [
        ("workload.deploy", {}, True),
        ("workload.deploy", {"empty": True}, False),
        ("workload.update", {}, True),
        ("workload.power", {"action": "start"}, True),
        ("workload.power", {"action": "stop"}, False),
        ("workload.restore", {}, False),
        ("workload.remove", {}, False),
    ],
)
async def test_nothing_starts_an_application_without_its_data(action, params, refused):
    store = fleet(installed())
    await surveyed(store, Asked(said=said()))
    why = gone_data.blocked(store, action, {"workload": "notes", **params})
    assert bool(why) is refused


async def test_a_health_restart_is_refused_too():
    store = fleet(installed())
    await surveyed(store, Asked(said=said()))
    store.put("service", "wl-notes", {"id": "wl-notes", "workload_id": "notes"})
    assert gone_data.blocked(store, "service.restart", {"service": "wl-notes"})


def everything(w):
    return [f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes]


async def test_lost_is_only_said_after_two_rounds_that_agree():
    store, seen = fleet(installed()), {}
    doc = await surveyed(store, Asked(said=said()), rounds=1, seen=seen)
    assert doc["state"] == "running" and not doc.get("data_gone")
    # A round that could not tell, or found it, starts the count again.
    await surveyed(store, Asked(said=said("unknown")), rounds=1, seen=seen)
    doc = await surveyed(store, Asked(said=said()), rounds=1, seen=seen)
    assert not doc.get("data_gone")
    doc = await surveyed(store, Asked(said=said()), rounds=1, seen=seen)
    assert doc["data_gone"]["kind"] == "lost"


@pytest.mark.parametrize("code", [1, 125])  # a broken configuration is a 1 too
async def test_a_podman_that_fails_says_nothing_about_the_data(code):
    doc = await surveyed(fleet(installed()), Asked(said=said(), broken=code))
    assert doc["state"] == "running" and not doc.get("data_gone")
    with pytest.raises(Untouched):
        await gone_data.may_set_up_empty(installed(), Asked(said=said(), broken=code))


async def test_nothing_is_said_while_a_container_that_holds_the_data_runs():
    w = installed()
    holder = next(w.container(s.name) for s in w.services if s.volumes)
    doc = await surveyed(fleet(w), Asked(said=said(), running=[holder]))
    assert doc["state"] == "running" and not doc.get("data_gone")


async def test_a_backed_up_application_is_sent_to_its_backup():
    w = installed(app())
    store = fleet(w)
    record = {"workload_id": "notes", "state": "complete", "created_at": "2026-12-01T03:00:00Z"}
    store.put("backup", "old", record)
    store.put("backup", "new", record | {"created_at": "2026-12-20T03:00:00Z"})
    store.put("backup", "half", record | {"created_at": "2026-12-25T03:00:00Z", "partial": True})
    doc = await surveyed(store, Asked(said=said()))
    assert "2026-12-20 03:00" in doc["message"] and "no backup" not in doc["message"]
    why = gone_data.blocked(store, "workload.deploy", {"workload": "notes"})
    assert "2026-12-20 03:00" in why


async def test_data_that_returns_undoes_only_what_the_survey_did():
    w = installed()
    store = fleet(w)
    await surveyed(store, Asked(said=said()))
    # A person stopped it meanwhile.
    store.put("workload", w.id, store.get("workload", w.id) | {"state": "stopped"})
    doc = await surveyed(store, Asked(everything(w), said()))
    assert doc["state"] == "stopped" and not doc.get("data_gone") and not doc["message"]

    # Something else failed it meanwhile: that stays, with what it said.
    store = fleet(w)
    await surveyed(store, Asked(said=said()))
    other = {"message": "The restore did not work.", "message_i18n": None}
    store.put("workload", w.id, store.get("workload", w.id) | other)
    doc = await surveyed(store, Asked(everything(w), said()))
    assert doc["state"] == "failed" and doc["message"] == "The restore did not work."
    assert not doc.get("data_gone")


def test_setting_up_again_is_only_offered_without_anything_to_restore():
    assert gone_data.can_set_up_again(plain())
    assert not gone_data.can_set_up_again(app())


async def test_setting_up_again_is_asked_of_a_person_one_question_per_host():
    one = installed()
    store = fleet(one)
    await surveyed(store, Asked(said=said()))
    [offer] = gone_data.proposals(store.list("workload"), str)
    assert offer.ask and [s.action for s in offer.steps] == ["workload.deploy"]
    assert offer.steps[0].params == {"workload": "notes", "host": "linux:a", "empty": True}
    assert _waits_for_a_person(offer.steps[0])

    store = fleet(one, installed(plain(id="second")))
    await surveyed(store, Asked(said=said()))
    [offer] = gone_data.proposals(store.list("workload"), str)
    assert offer.target == "host/linux:a" and len(offer.steps) == 2
    assert "disk" in offer.reason


async def test_setting_up_again_looks_once_more_before_it_makes_empty_data():
    w = installed()
    await gone_data.may_set_up_empty(w, Asked(said=said()))
    every = [f"opstend-{w.id}-{v.name}" for s in w.services for v in s.volumes]
    for runner in (Asked(every, said()), Asked(said=said("missing", "/d")), Asked(said=None)):
        with pytest.raises(Untouched):
            await gone_data.may_set_up_empty(w, runner)
    with pytest.raises(Untouched):
        await gone_data.may_set_up_empty(installed(app()), Asked(said=said()))
