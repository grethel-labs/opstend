"""Moving finished years of the audit log out of a controller (#917)."""

import gzip
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from opstend.config import Config
from opstend.core import audit
from opstend.core.audit import AuditLog, chain_holds, read_export
from opstend.core.jobs import ActionRegistry, Engine, Job, Step, StepFailed
from opstend.core.models import Node
from opstend.core.policy import Autonomy, Category, Policy
from opstend.core.store import Store
from opstend.disaster import audit_archive
from opstend.settings_change import Change
from opstend.settings_index import AuditYears
from opstend.workloads import locations, offsite, outside
from opstend.workloads.locations import Location

NOW = datetime(2026, 3, 1, tzinfo=UTC)


def log_of(*years, monkeypatch):
    log = AuditLog()
    for n, year in enumerate(years):

        class Then(datetime):
            @classmethod
            def now(cls, tz=None, _year=year, _n=n):
                return datetime(_year, 6, 1, 0, 0, _n, tzinfo=UTC)

        monkeypatch.setattr(audit, "datetime", Then)
        log.record("ada", "session.login", f"user/{n}")
    monkeypatch.setattr(audit, "datetime", datetime)
    return log


def targets(log):
    return sorted(e["target"] for e in log.entries())


def test_a_finished_year_is_the_oldest_one_before_this_one(monkeypatch):
    assert log_of(2024, 2025, 2026, monkeypatch=monkeypatch).finished_year(NOW) == 2024
    assert log_of(2026, monkeypatch=monkeypatch).finished_year(NOW) is None
    assert AuditLog().finished_year(NOW) is None


def test_the_part_of_a_year_is_the_unbroken_start(monkeypatch):
    log = log_of(2024, 2025, monkeypatch=monkeypatch)
    rows, early = log.segment(2024)
    assert [r[4] for r in rows] == ["user/0"] and not early


def test_an_entry_of_a_later_year_in_between_ends_the_file_before_it(monkeypatch):
    """The clock jumped ahead once and back again."""
    log = log_of(2024, 2026, 2024, monkeypatch=monkeypatch)
    rows, early = log.segment(2024)
    assert [r[4] for r in rows] == ["user/0"] and early


def test_cutting_leaves_a_chain_that_still_checks_out_and_says_so_itself(monkeypatch):
    log = log_of(2024, 2024, 2025, monkeypatch=monkeypatch)
    rows, _ = log.segment(2024)
    log.trim(rows, "ada", {"year": 2024})
    assert [e["action"] for e in log.entries()] == ["audit.archived", "session.login"]
    assert log.verify()
    log.record("ada", "session.login", "user/3")
    assert log.verify() and chain_holds(read_export(log.export(10**6)))
    copy = AuditLog()
    copy.load(read_export(log.export(10**6)))
    assert copy.verify() and copy.head() == log.head()


def test_cutting_twice_keeps_the_link(monkeypatch):
    log = log_of(2023, 2024, 2025, monkeypatch=monkeypatch)
    first, _ = log.segment(2023)
    log.trim(first, "ada", {})
    second, _ = log.segment(2024)
    assert second[0][8] == first[-1][9]
    log.trim(second, "ada", {})
    assert log.verify() and targets(log)[-1] == "user/2"


def test_nothing_is_cut_when_the_log_is_no_longer_what_was_written_to_the_file(monkeypatch):
    log = log_of(2024, 2025, monkeypatch=monkeypatch)
    rows, _ = log.segment(2024)
    other = [[*rows[-1][:9], "0" * 64]]
    with pytest.raises(audit.Moved):
        log.trim(other, "ada", {})
    with pytest.raises(audit.Moved):
        log.trim([[*rows[0][:8], "f" * 64, rows[0][9]]], "ada", {})
    assert len(log.entries()) == 2 and log.verify()


def test_entries_of_the_running_year_are_never_cut(monkeypatch):
    log = log_of(2024, 2026, monkeypatch=monkeypatch)
    rows = [r for r in log._rows()]
    with pytest.raises(audit.Moved):
        log.trim(rows, "ada", {}, now=NOW)
    assert targets(log) == ["user/0", "user/1"]


def test_the_copy_of_a_log_that_was_cut_is_not_called_cut_short(monkeypatch):
    log = log_of(2024, 2025, monkeypatch=monkeypatch)
    log.trim(log.segment(2024)[0], "ada", {})
    assert log.export_cut(10**6)[1] is False
    assert log.export_cut(1)[1] is True


class Storage:
    """A repository as `opstend offsite` reaches it: restic calls, files kept in memory."""

    def __init__(self):
        self.kept: list[dict] = []
        self.broken = self.spoils = False
        self.unreadable = ""
        self.read_fails = ""  # what every restore says instead of reading
        self.calls: list[tuple] = []

    def __call__(self, *args, check=True):
        self.calls.append(args)
        out = ""
        if args[0] == "snapshots":
            tags = args[args.index("--tag") + 1].split(",")
            found = [k for k in self.kept if set(tags) <= set(k["tags"])]
            out = json.dumps([{n: v for n, v in k.items() if n != "data"} for k in found])
        elif args[0] == "backup":
            if self.broken:
                raise offsite.OffsiteError("the storage is gone")
            path = Path(args[-1])
            tags = args[args.index("--tag") + 1].split(",")
            data = path.read_bytes()
            ident = hashlib.sha256(data + str(len(self.kept)).encode()).hexdigest()
            self.kept.append({"id": ident, "tags": tags, "paths": [str(path)], "data": data})
            out = json.dumps({"message_type": "summary", "snapshot_id": ident})
        elif args[0] == "restore":
            item = next(k for k in self.kept if k["id"] == args[1].split(":")[0])
            if self.read_fails:
                raise offsite.OffsiteError(self.read_fails)
            if item["id"] == self.unreadable:
                raise offsite.OffsiteError("ciphertext verification failed")
            data = b"spoilt" if self.spoils else item["data"]
            (Path(args[-1]) / Path(item["paths"][0]).name).write_bytes(data)
        return subprocess.CompletedProcess(args, 0, out, "")

    def restore_folder(self, snapshot, folder, target):
        self("restore", f"{snapshot}:{folder}", "--target", str(target))

    def open(self):
        pass

    def snapshots(self, *_tags):
        return []

    def open_or_create(self):
        return False


async def no_wait(_):
    return None


def a_controller(tmp_path, monkeypatch, *years, storage):
    log = log_of(*years, monkeypatch=monkeypatch)
    store = Store()
    for kind, ident, doc in (
        ("node", "node-a", Node(id="node-a", name="alpha", address="10.0.0.1").model_dump(mode="json")),
        (locations.KIND, "l1", Location(id="l1", name="NAS", kind="sftp", target={
            "host": "10.0.0.2", "user": "u", "path": "/srv/x"}).model_dump(mode="json")),
        ("job", "j1", {"state": "running", "approved_by": "ada", "steps": [
            {"action": audit_archive.ACTION, "params": {"location": "l1"}}]}),
    ):  # fmt: skip
        store.put(kind, ident, doc)
    store.set_meta(audit_archive.SETTING, "l1")
    monkeypatch.setattr(Config, "load", lambda _path: SimpleNamespace(data_dir=str(tmp_path)))

    async def storage_call(_runner, _loc, op, **more):
        assert op == "audit"
        private = tmp_path / f"private-{len(storage.calls)}"
        private.mkdir()
        try:
            return offsite.push_audit(storage, {"name": more["name"], "create": False}, private)
        except offsite.OffsiteError as exc:  # as `outside` passes it on
            if exc.kind:
                raise outside.Refused(str(exc), exc.kind) from exc
            raise outside.Failed(str(exc)) from exc

    async def write(command):
        if command["op"] == "put":
            store.put(command["kind"], command["id"], command["data"])
        else:
            store.delete(command["kind"], command["id"])

    return SimpleNamespace(
        store=store,
        audit=log,
        write=write,
        demo=False,
        config=SimpleNamespace(node=SimpleNamespace(id="node-a"), data_dir=str(tmp_path)),
        backend=SimpleNamespace(backup_ops=lambda: SimpleNamespace(storage_call=storage_call)),
        runner_for=lambda _node: None,
    )


async def test_finished_years_are_moved_out_and_the_files_read_without_opstend(
    tmp_path, monkeypatch
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2023, 2024, 2999, storage=storage)
    done = await audit_archive.archive_own(rt, "j1")
    assert [f["year"] for f in done["files"]] == [2023, 2024]
    assert targets(rt.audit) == ["audit", "audit", "user/2"] and rt.audit.verify()
    first, second = (audit.check_year(k["data"]) for k in storage.kept)
    assert second["follows"] == first["ends"]
    assert [r["year"] for r in audit_archive.records(rt.store)] == [2023, 2024]
    assert not list((tmp_path / "audit-archive").iterdir()), "nothing is left lying here"
    assert (await audit_archive.archive_own(rt, "j1"))["files"] == []


@pytest.mark.parametrize("trouble", ["broken", "spoils"])
async def test_nothing_is_lost_when_the_storage_fails_and_the_next_run_is_fine(
    tmp_path, monkeypatch, trouble
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    setattr(storage, trouble, True)
    with pytest.raises(audit_archive.Stopped):
        await audit_archive.archive_own(rt, "j1")
    assert targets(rt.audit) == ["user/0", "user/1"] and rt.audit.verify()
    assert not audit_archive.records(rt.store)
    setattr(storage, trouble, False)
    assert len((await audit_archive.archive_own(rt, "j1"))["files"]) == 1


async def test_after_a_restore_the_same_part_is_only_cut_not_stored_again(tmp_path, monkeypatch):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    before = AuditLog()
    before.load(read_export(rt.audit.export(10**6)))
    await audit_archive.archive_own(rt, "j1")
    rt.audit = before
    await audit_archive.archive_own(rt, "j1")
    assert len(storage.kept) == 1 and targets(rt.audit) == ["audit", "user/1"]


@pytest.mark.parametrize("why", ["no job", "waiting", "not approved", "off", "other place"])
async def test_a_node_moves_nothing_without_an_approved_job_of_its_own_state(
    tmp_path, monkeypatch, why
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    monkeypatch.setattr(audit_archive.asyncio, "sleep", no_wait)
    job = rt.store.get("job", "j1")
    if why == "waiting":
        rt.store.put("job", "j1", {**job, "state": "awaiting_approval"})
    if why == "not approved":
        rt.store.put("job", "j1", {**job, "approved_by": None})
    if why == "off":
        rt.store.set_meta(audit_archive.SETTING, "")
    if why == "other place":
        rt.store.set_meta(audit_archive.SETTING, "l2")
    with pytest.raises(audit_archive.Stopped):
        await audit_archive.archive_own(rt, "j2" if why == "no job" else "j1")
    assert targets(rt.audit) == ["user/0", "user/1"] and not storage.calls


async def test_the_files_are_no_application_copies_and_thinning_out_never_takes_them(
    tmp_path, monkeypatch
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    await audit_archive.archive_own(rt, "j1")
    listed = offsite.Restic.snapshots(
        lambda *_a: subprocess.CompletedProcess([], 0, json.dumps(
            [{n: v for n, v in k.items() if n != "data"} for k in storage.kept]), "")
    )  # fmt: skip
    assert listed == []
    storage.calls.clear()
    offsite.forget(storage, {"workload": "gitea", "keep": {"daily": 1}})
    forgotten = [a for a in storage.calls if a[0] == "forget"]
    assert all("app=gitea" in a for a in forgotten) and storage.kept


def test_a_removed_location_that_still_holds_files_is_said():
    store = Store()
    store.put(audit_archive.KIND, "r", {"node": "a", "year": 2024, "first": 1,
                                        "location": "gone", "where": "sftp: nas"})  # fmt: skip
    (said,) = audit_archive.notice(store)
    assert "2024" in said["detail"] and "sftp: nas" in said["detail"]


def test_a_changed_file_does_not_check_out(monkeypatch):
    log = log_of(2024, 2999, monkeypatch=monkeypatch)
    packed = audit.pack_year(log.segment(2024)[0], "node-a", 2024)
    text = gzip.decompress(packed).replace(b'"ada"', b'"eve"')
    for bad in (gzip.compress(text), packed[:40]):
        with pytest.raises(ValueError):
            audit.check_year(bad)


@pytest.mark.parametrize(("new", "said"), [("loc1", True), ("", False)])
def test_whoever_approves_reads_where_the_years_go_and_that_the_log_gets_shorter(new, said):
    store = Store()
    store.put(
        locations.KIND,
        "loc1",
        {"id": "loc1", "name": "Cellar", "kind": "rest", "target": {}, "use": "backup"},
    )
    rt = SimpleNamespace(store=store, policy=Policy())
    change = Change(AuditYears(), "", {"location": "x" if not new else ""}, {"location": new})
    text = " ".join(AuditYears().remarks(rt, change))
    assert ("Cellar" in text and "shorter" in text) is said


def two_controllers(tmp_path, monkeypatch, *, storage, other):
    """This node and one more; `other` is what asking that one answers or raises."""
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    rt.store.put(
        "node", "node-b", Node(id="node-b", name="beta", address="10.0.0.3").model_dump(mode="json")
    )
    monkeypatch.setattr(audit_archive.auditlogs, "controllers", lambda _rt: ["node-b"])

    async def ask(_rt, _node, _job):
        if isinstance(other, Exception):
            raise other
        return other

    monkeypatch.setattr(audit_archive, "_ask", ask)
    said: list[str] = []
    ctx = SimpleNamespace(job=SimpleNamespace(id="j1"), log=said.append)
    return rt, ctx, said


async def test_all_controllers_moved_and_the_job_has_nothing_to_add(tmp_path, monkeypatch):
    rt, ctx, _ = two_controllers(tmp_path, monkeypatch, storage=Storage(), other={"files": []})
    result = await audit_archive.Archive(rt).run({"location": "l1"}, ctx)
    assert len(result["files"]) == 1 and not result["missing"]
    assert "note" not in result and "partly" not in result


async def test_one_controller_missing_is_said_in_the_result(tmp_path, monkeypatch):
    away = audit_archive.Stopped("NAS could not be reached.", "ssh: connect to host: timed out")
    rt, ctx, _ = two_controllers(tmp_path, monkeypatch, storage=Storage(), other=away)
    result = await audit_archive.Archive(rt).run({"location": "l1"}, ctx)
    note = result["note"]
    assert "beta" in note and "Nothing was removed there" in note and "again" in note
    assert "NAS" in note and "ssh:" not in note, "the raw message is a detail only"
    assert result["details"] == {"beta": "ssh: connect to host: timed out"}
    assert list(result["partly"]["missing"]) == ["beta"] and len(result["partly"]["files"]) == 1


async def test_no_controller_moved_anything_and_the_job_failed(tmp_path, monkeypatch):
    storage = Storage()
    storage.broken = True
    rt, ctx, _ = two_controllers(
        tmp_path, monkeypatch, storage=storage, other=audit_archive.Stopped("It is asleep.")
    )
    with pytest.raises(StepFailed) as failed:
        await audit_archive.Archive(rt).run({"location": "l1"}, ctx)
    said = str(failed.value)
    assert "alpha" in said and "beta" in said and "NAS" in said and "Nothing was removed" in said
    assert "the storage is gone" not in said
    assert "the storage is gone" in failed.value.output["details"]["alpha"]
    assert targets(rt.audit) == ["user/0", "user/1"]


async def test_a_copy_that_cannot_be_read_any_more_does_not_block_the_next_one(
    tmp_path, monkeypatch
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    before = AuditLog()
    before.load(read_export(rt.audit.export(10**6)))
    await audit_archive.archive_own(rt, "j1")
    rt.audit = before
    storage.unreadable = storage.kept[0]["id"]
    assert len((await audit_archive.archive_own(rt, "j1"))["files"]) == 1
    assert len(storage.kept) == 2 and targets(rt.audit) == ["audit", "user/1"]


@pytest.mark.parametrize(
    ("level", "said"),
    [
        (None, "by itself, each year, without asking again"),
        (Autonomy.PROPOSE, "waits for you"),
        (Autonomy.OBSERVE, "nothing is moved"),
    ],
)
def test_the_approval_says_whether_the_moves_after_it_will_ask_again(level, said):
    """`None`: a fleet with the defaults."""
    store = Store()
    store.put(
        locations.KIND,
        "loc1",
        {"id": "loc1", "name": "Cellar", "kind": "rest", "target": {}, "use": "backup"},
    )
    policy = Policy()
    if level:
        policy.autonomy[Category.BACKUP] = level
    rt = SimpleNamespace(store=store, policy=policy)
    change = Change(AuditYears(), "", {"location": ""}, {"location": "loc1"})
    assert said in " ".join(AuditYears().remarks(rt, change))


async def test_a_job_started_by_hand_says_which_year_is_over(tmp_path, monkeypatch):
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=Storage())
    said = await audit_archive.Archive(rt).preview({"location": "l1"}, None)
    assert "entries of 2024, which is over" in said


@pytest.mark.parametrize(
    ("trouble", "value", "damaged"),
    [
        ("spoils", True, True),
        ("read_fails", "decrypting blob <data/1f> failed: ciphertext verification failed", True),
        ("read_fails", "connection lost", False),
        ("broken", True, False),
    ],
)
async def test_a_copy_that_comes_back_wrong_is_told_apart_from_a_storage_that_is_away(
    tmp_path, monkeypatch, trouble, value, damaged
):
    storage = Storage()
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=storage)
    setattr(storage, trouble, value)
    with pytest.raises(audit_archive.Stopped) as stopped:
        await audit_archive.archive_own(rt, "j1")
    assert ("does not match the original" in str(stopped.value)) is damaged
    assert ("could not be reached or used" in str(stopped.value)) is not damaged
    assert targets(rt.audit) == ["user/0", "user/1"]


async def test_a_job_started_by_hand_has_the_reason_the_proposed_one_has(tmp_path, monkeypatch):
    rt = a_controller(tmp_path, monkeypatch, 2024, 2999, storage=Storage())
    reg = ActionRegistry()
    reg.register(audit_archive.Archive(rt))
    engine = Engine(rt.store, AuditLog(), reg)
    steps = [Step(action=audit_archive.ACTION, params={"location": "l1"})]
    job = await engine.preview(Job(title="t", category="audit", target="audit", steps=steps))
    assert job.reason == "The log holds entries of 2024, which is over"
    kept = await engine.preview(
        Job(title="t", category="audit", target="audit", steps=steps, reason="mine")
    )
    assert kept.reason == "mine"


def test_no_login_of_the_storage_reaches_what_a_person_reads(tmp_path, monkeypatch):
    key = "-----BEGIN OPENSSH PRIVATE KEY-----\nmadeUpKeyLine0123456789\n-----END-----"
    secrets = {"login": "made-up-password", "secret_key": "madeUpSecretKey42", "ssh_key": key}
    said = "Fatal: refused made-up-password madeUpSecretKey42 madeUpKeyLine0123456789 at x"

    def refuse(*_):
        raise offsite.OffsiteError(said, kind="damaged")

    monkeypatch.setattr(offsite, "push_audit", refuse)
    monkeypatch.setattr(offsite, "repository", lambda *a, **k: ("repo", {}, []))
    with pytest.raises(offsite.OffsiteError) as failed:
        offsite.handle({"op": "audit", "target": {"kind": "rest"}, "secrets": secrets})
    assert str(failed.value) == "Fatal: refused *** *** *** at x" and failed.value.kind == "damaged"
