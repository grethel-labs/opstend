"""What OpenBao holds that is younger than the backup it is restored to (#932): found
before the restore, held in memory, written back after it where the restored one differs."""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import test_openbao
from appbao import AppBao
from opstend import appaccess, openbao, secrets_carry, secretstore
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import NOTE
from opstend.runtime import Runtime
from opstend.secrets import MissingKey
from opstend.workloads.backup_ops import BackupOps
from opstend.workloads.backups import Backup
from test_openbao import managed

THEN = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
SECRET = "s3cret-value"  # must show up nowhere but in the entries themselves
rt = test_openbao.rt  # the fixture: a fleet without OpenBao yet


class Bao:
    """The KV engine as far as the carrying over needs it."""

    def __init__(self):
        self.entries: dict[str, dict] = {}
        self.unreadable: set[str] = set()

    def put(self, path, value, made=0, changed=None, deleted=False):
        """Minutes after the backup; negative is before it."""
        created = THEN + timedelta(minutes=made)
        updated = THEN + timedelta(minutes=made if changed is None else changed)
        self.entries[path] = {
            "data": {"value": value}, "version": 1, "created": created, "updated": updated,
            "deleted": deleted,
        }  # fmt: skip

    def tree(self, _path, limit=500):
        return sorted(self.entries)[:limit]

    def metadata(self, path):
        e = self.entries[path]
        return {
            "created_time": e["created"].isoformat().replace("+00:00", "Z"),
            "updated_time": e["updated"].isoformat().replace("+00:00", "Z"),
            "current_version": e["version"],
            "versions": {
                str(e["version"]): {
                    "deletion_time": e["updated"].isoformat().replace("+00:00", "Z")
                    if e["deleted"]
                    else "",
                    "destroyed": False,
                }
            },
        }

    def fields(self, path):
        if path in self.unreadable:
            raise openbao.Unavailable("OpenBao refused")
        e = self.entries.get(path)
        if e is None or e["deleted"]:
            raise KeyError(path)
        return dict(e["data"]), e["version"]

    def write_fields(self, path, data, cas):
        e = self.entries.get(path)
        assert cas == (e["version"] if e else 0)
        self.entries[path] = {"data": dict(data), "version": cas + 1, "deleted": False}
        return cas + 1


def before_and_after():
    live = Bao()
    live.put("apps/a/old", "same", made=-60)
    live.put("apps/a/changed", SECRET, made=-60, changed=10)
    live.put("apps/a/new", SECRET + "2", made=10)
    live.put("apps/a/gone", "x", made=10, deleted=True)
    live.put("apps/a/skewed", "kept", made=-0.25)  # within the slack for clocks
    restored = Bao()
    restored.put("apps/a/old", "same", made=-60)
    restored.put("apps/a/changed", "the old one", made=-60)
    restored.put("apps/a/skewed", "kept", made=-0.25)
    return live, restored


def test_only_what_is_younger_than_the_backup_is_held_and_deleted_versions_are_left_alone():
    live, _ = before_and_after()
    held = secrets_carry.collect(live, THEN)
    assert sorted(held) == ["apps/a/changed", "apps/a/new", "apps/a/skewed"]
    # A deleted version is told apart, so that the question names it.
    assert secrets_carry.younger(live, THEN)["apps/a/gone"] == "deleted"
    assert SECRET not in repr(held)


def test_a_value_that_cannot_be_read_stops_before_anything_else():
    live, _ = before_and_after()
    live.unreadable.add("apps/a/new")
    with pytest.raises(openbao.Unavailable):
        secrets_carry.collect(live, THEN)


@pytest.mark.parametrize(
    ("mode", "written", "older", "changed"),
    [
        ("all", {"apps/a/changed", "apps/a/new"}, [], SECRET),
        ("new", {"apps/a/new"}, ["apps/a/changed"], "the old one"),
    ],
)
def test_only_what_really_differs_after_the_restore_is_written(mode, written, older, changed):
    live, restored = before_and_after()
    held = secrets_carry.collect(live, THEN)
    began, done = THEN + timedelta(hours=1), set()
    assert secrets_carry.write_back(restored, held, mode, began, done) == older
    assert done == written
    assert restored.fields("apps/a/changed")[0]["value"] == changed
    assert restored.fields("apps/a/new")[0]["value"] == SECRET + "2"
    # Run again, after a failure halfway: nothing is written twice.
    versions = {p: e["version"] for p, e in restored.entries.items()}
    assert secrets_carry.write_back(restored, held, mode, began, done) == older
    assert {p: e["version"] for p, e in restored.entries.items()} == versions


# --- around a restore, with OpenBao behind its API -------------------------------------------


@pytest.fixture
def app_bao(monkeypatch):
    fake = AppBao()
    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(fake))
    secretstore._clients.clear()
    secretstore._synced.clear()
    return fake


async def fleet(rt, unseal="auto"):
    """OpenBao as OpsTend runs it, a backup of it, and an entry stored after that."""
    await managed(rt, unseal=unseal)
    rt.store.put("workload", "openbao", {"id": "openbao", "name": "OpenBao", "state": "running"})
    record = Backup(
        workload_id="openbao", name="OpenBao", kind="manual", host_id="h", stored_on="h",
        node_id="n", state="complete", created_at=THEN, workload={},
    )  # fmt: skip
    rt.store.put("backup", record.id, record.model_dump(mode="json"))
    rt.store.put("job", "j1", {"id": "j1", "state": "running", "steps": []})
    safety = record.model_copy(update={"id": "beefbeefbeef", "kind": "before-restore"})
    return record, safety


def later(app_bao, path="apps/wiki/key"):
    when = (THEN + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
    app_bao.data[path] = {"data": {"value": SECRET}, "version": 1, "created": when, "updated": when}


def restoring(rt, app_bao, safety, seen):
    async def do(replacing=None):
        seen.append(secrets_carry.pending(rt.store))
        if replacing:
            await replacing()
        rt.store.put("backup", safety.id, safety.model_dump(mode="json"))
        app_bao.data.clear()  # as it was at the backup
        app_bao.sealed = True
        return {"safety_backup": safety.id}

    return do


async def test_entries_younger_than_the_backup_are_written_back_and_told_by_name(rt, app_bao):
    record, safety = await fleet(rt)
    later(app_bao)
    seen: list = []
    do = restoring(rt, app_bao, safety, seen)
    done = await secrets_carry.restore(rt, "j1", record, "all", do)
    assert app_bao.data["apps/wiki/key"]["data"] == {"value": SECRET} and not app_bao.sealed
    assert seen[0]["paths"] == ["apps/wiki/key"] and secrets_carry.pending(rt.store) is None
    assert "apps/wiki/ key" in done[NOTE] and SECRET not in str(done)
    held = [rt.store.list(kind) for kind in ("job", "secret", "workload")]
    assert SECRET not in str(held) + str(rt.store.meta(secrets_carry.CARRY))


async def test_as_at_the_backup_writes_nothing(rt, app_bao):
    record, safety = await fleet(rt)
    later(app_bao)
    do = restoring(rt, app_bao, safety, [])
    done = await secrets_carry.restore(rt, "j1", record, "none", do)
    assert app_bao.data == {} and "a backup of its own" in done[NOTE]


async def test_nothing_is_taken_from_openbao_until_the_entries_are_back(rt, app_bao):
    record, safety = await fleet(rt)
    later(app_bao)
    sid = "wiki-db"
    rt.store.put("secret", sid, {"id": sid, "held": "openbao", "path": "apps/wiki/key",
                                 "owner": "workload/wiki"})  # fmt: skip
    plain = restoring(rt, app_bao, safety, [])

    async def do(replacing):
        result = await plain(replacing)
        with pytest.raises(MissingKey, match="being restored"):
            rt.vault.reveal(sid)
        return result

    await secrets_carry.restore(rt, "j1", record, "all", do)


async def test_nobody_unsealing_in_time_names_the_entries_and_the_backup(rt, app_bao, monkeypatch):
    record, safety = await fleet(rt, unseal="manual")
    later(app_bao)
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(secrets_carry, "_clock", lambda: now[0])
    monkeypatch.setattr(secrets_carry, "_sleep", sleep)
    with pytest.raises(RuntimeError) as caught:
        await secrets_carry.restore(rt, "j1", record, "all", restoring(rt, app_bao, safety, []))
    assert "apps/wiki/ key" in str(caught.value) and SECRET not in str(caught.value)
    assert secrets_carry.UNSEAL_WAIT <= now[0] < secrets_carry.UNSEAL_WAIT + 10
    assert secrets_carry.pending(rt.store) is None


async def test_the_question_names_what_is_younger_and_the_programs_that_lose_their_login(
    rt, app_bao
):
    record, _ = await fleet(rt, unseal="manual")
    app_bao.sealed = False
    later(app_bao)
    for demo in rt.store.list("app_access"):
        rt.store.delete("app_access", demo["id"])
    rt.store.put(
        "app_access", "ci", {"name": "ci", "renewed_at": (THEN + timedelta(hours=1)).timestamp()}
    )
    found = await secrets_carry.look(rt, record)
    assert found == {
        "entries": {"new": ["apps/wiki/key"], "changed": [], "deleted": []},
        "accesses": ["ci"],
        "manual": True,
    }
    said = secrets_carry.question(found, "Restore", rt.store)
    assert said.startswith("Restore. New since the backup, and written back: apps/wiki/ key.")
    assert "ci" in said and "half an hour" in said and SECRET not in said
    app_bao.sealed = True
    assert (await secrets_carry.look(rt, record))["entries"] is None


async def test_a_restore_cut_off_before_the_writing_back_says_names_and_backup(rt, app_bao):
    _, safety = await fleet(rt)
    rt.store.put("job", "j1", {"id": "j1", "state": "failed", "steps": [],
                               "created_at": THEN.isoformat()})  # fmt: skip
    kept = {"job": "j1", "workload": "openbao", "paths": ["apps/wiki/key"], "replacing": True}
    rt.store.apply({"op": "meta", "key": secrets_carry.CARRY, "value": json.dumps(kept)})
    safety.created_at = THEN + timedelta(days=2)
    rt.store.put("backup", safety.id, safety.model_dump(mode="json"))
    ops = BackupOps(
        store=rt.store, write=rt.write, vault=rt.vault, pull=None, side=None, restore_checks=None
    )
    job, message = await ops.say_what_was_not_written_back()
    assert (
        job == "j1"
        and "apps/wiki/ key" in message
        and "was cut off" in message
        and "2026-01-03" in message
    )
    assert rt.store.get("workload", "openbao")["message"] == message
    assert rt.store.meta(secrets_carry.CARRY) == "null"


def test_the_web_app_is_told_which_backups_carry_and_the_job_says_the_choice():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        record = Backup(
            workload_id="openbao", name="OpenBao", kind="manual", host_id="h", stored_on="h",
            node_id="n", state="complete", created_at=THEN, workload={},
        )  # fmt: skip
        rt.store.put("backup", record.id, record.model_dump(mode="json"))
        assert client.get("/api/workloads/openbao/backups").json()["carries"]
        asked = {"action": "restore", "backup": record.id, "newer": "new"}
        job = client.post("/api/workloads/openbao/actions", json=asked).json()
        step = job["steps"][0]
        assert step["params"]["newer"] == "new" and "workstation" in step["params"]["accesses"]
        assert "workstation" in step["effect"]


def test_many_entries_are_named_by_place_and_the_rest_counted(rt):
    said = secrets_carry.listed(rt.store, [f"apps/wiki/k{n:02}" for n in range(15)])
    assert said.startswith("apps/wiki/ k00, k01,") and said.endswith("k11 and 3 more entries")


async def test_an_entry_deleted_since_the_backup_is_named_as_back(rt, app_bao):
    record, safety = await fleet(rt)
    later(app_bao)
    plain = restoring(rt, app_bao, safety, [])

    async def do(replacing):
        result = await plain(replacing)
        long_ago = "2000-01-01T00:00:00Z"
        app_bao.data["apps/wiki/gone"] = {"data": {"value": "x"}, "version": 1,
                                          "created": long_ago, "updated": long_ago}  # fmt: skip
        return result

    done = await secrets_carry.restore(rt, "j1", record, "all", do)
    assert "deleted since the backup are there again: apps/wiki/ gone." in done[NOTE]


async def test_new_only_says_which_entries_have_the_old_value_and_where_the_new_one_is(rt, app_bao):
    record, safety = await fleet(rt)
    later(app_bao)
    plain = restoring(rt, app_bao, safety, [])

    async def do(replacing):
        result = await plain(replacing)
        app_bao.data["apps/wiki/key"] = {"data": {"value": "the old one"}, "version": 1}
        return result

    done = await secrets_carry.restore(rt, "j1", record, "new", do)
    assert app_bao.data["apps/wiki/key"]["data"] == {"value": "the old one"}
    assert "have the value of the backup: apps/wiki/ key." in done[NOTE]
    assert "a backup of its own" in done[NOTE] and SECRET not in str(done)


async def test_a_job_cut_off_while_waiting_keeps_the_names_for_afterwards(rt, app_bao, monkeypatch):
    """Found live: a restart of OpsTend cancels the job's task, and the names were cleared
    with it, so that nothing said what was not written back."""
    record, safety = await fleet(rt, unseal="manual")
    later(app_bao)

    async def cut(_):
        raise asyncio.CancelledError

    monkeypatch.setattr(secrets_carry, "_sleep", cut)
    with pytest.raises(asyncio.CancelledError):
        await secrets_carry.restore(rt, "j1", record, "all", restoring(rt, app_bao, safety, []))
    assert json.loads(rt.store.meta(secrets_carry.CARRY))["paths"] == ["apps/wiki/key"]


async def test_a_restore_cut_off_during_the_backup_before_it_says_that_nothing_was_put_back(
    rt, app_bao
):
    record, _ = await fleet(rt)
    later(app_bao)

    async def cut(replacing):
        raise asyncio.CancelledError  # OpsTend stops while the data there now is saved

    with pytest.raises(asyncio.CancelledError):
        await secrets_carry.restore(rt, "j1", record, "all", cut)
    rt.store.put("job", "j1", {"id": "j1", "state": "failed", "steps": [],
                               "created_at": THEN.isoformat()})  # fmt: skip
    assert secrets_carry.pending(rt.store) is None  # nothing stays locked
    ops = BackupOps(
        store=rt.store, write=rt.write, vault=rt.vault, pull=None, side=None, restore_checks=None
    )
    _, message = await ops.say_what_was_not_written_back()
    assert "before anything was put back" in message and "apps/wiki" not in message


async def test_with_nothing_younger_the_question_says_so_and_who_unseals(rt, app_bao):
    record, _ = await fleet(rt, unseal="manual")
    app_bao.sealed = False
    for demo in rt.store.list("app_access"):
        rt.store.delete("app_access", demo["id"])
    said = secrets_carry.question(await secrets_carry.look(rt, record), "Restore", rt.store)
    assert "Nothing new or changed was stored since the backup." in said
    assert "Whatever was deleted since the backup comes back." in said
    assert "has to unseal OpenBao afterwards" in said and "half an hour" not in said


@pytest.mark.parametrize("how", ["approle", "node"])
def test_a_token_openbao_does_not_know_any_more_is_replaced_at_once(how):
    """Found live: after a restore every node holds a token of the OpenBao that was there
    before, and was refused until it ran out."""
    known: list[str] = []
    logins: list[str] = []

    def answer(request):
        if request.url.path.endswith("/login"):
            logins.append(request.url.path)
            known.append(f"t{len(logins)}")
            return httpx.Response(200, json={"auth": {"client_token": known[-1]}})
        if request.headers.get("x-vault-token") not in known:
            return httpx.Response(403, json={"errors": ["permission denied"]})
        if request.url.path.endswith("/forbidden"):
            return httpx.Response(403, json={"errors": ["permission denied"]})
        return httpx.Response(200, json={"data": {"ok": True}})

    who = {"role_id": "r", "secret_id": "s"} if how == "approle" else {"node_role": "n"}
    bao = openbao.Client("https://bao.test", "", transport=httpx.MockTransport(answer), **who)
    assert bao.request("GET", "kv/x")["data"]["ok"] and len(logins) == 1
    known.clear()  # restored
    assert bao.request("GET", "kv/x")["data"]["ok"] and len(logins) == 2
    with pytest.raises(openbao.Unavailable):  # forbidden stays forbidden: once more, no loop
        bao.request("GET", "kv/forbidden")
    assert len(logins) == 3


async def test_every_entry_is_compared_also_beyond_five_hundred(rt, app_bao):
    """The listing stopped at 500, silently: what came after was lost again (#932)."""
    await fleet(rt)
    app_bao.sealed = False
    for n in range(620):
        later(app_bao, f"apps/wiki/k{n:03}")
    assert len(secrets_carry.collect(secretstore.client(rt), THEN)) == 620


async def test_nothing_is_stored_in_openbao_from_before_the_reading_until_it_is_back(
    rt, app_bao, monkeypatch
):
    record, safety = await fleet(rt)
    later(app_bao)
    plain = restoring(rt, app_bao, safety, [])
    collect = secrets_carry.collect
    refused = []

    def store(where):
        for attempt in (
            lambda bao: bao.write("apps/wiki/other", "late"),
            lambda bao: bao.write_fields("apps/wiki/other", {"value": "late"}, cas=0),
            lambda bao: bao.delete("apps/wiki/key"),
            lambda bao: bao.put_role("opstend-app-ci", {}),
        ):
            with pytest.raises(openbao.Unavailable, match="being restored"):
                attempt(secretstore.client(rt))
        refused.append(where)

    def while_reading(bao, since):
        store("reading")
        return collect(bao, since)

    monkeypatch.setattr(secrets_carry, "collect", while_reading)

    async def do(replacing):
        store("restoring")
        return await plain(replacing)

    await secrets_carry.restore(rt, "j1", record, "all", do)
    assert refused == ["reading", "restoring"]
    secretstore.client(rt).write("apps/wiki/other", "now")  # and afterwards again


@pytest.mark.parametrize("mode", ["all", "none"])
async def test_storing_is_refused_also_when_nothing_is_carried(rt, app_bao, mode):
    record, safety = await fleet(rt)
    app_bao.sealed = False
    plain = restoring(rt, app_bao, safety, [])

    async def do(replacing=None):
        with pytest.raises(openbao.Unavailable, match="being restored"):
            secretstore.client(rt).write("apps/wiki/other", "late")
        return await plain(replacing)

    await secrets_carry.restore(rt, "j1", record, mode, do)
    assert secrets_carry.pending(rt.store) is None


async def test_what_a_program_stored_after_the_restore_is_not_overwritten(rt, app_bao):
    """Programs with their own login write to OpenBao past OpsTend."""
    record, safety = await fleet(rt)
    later(app_bao)
    plain = restoring(rt, app_bao, safety, [])

    async def do(replacing):
        result = await plain(replacing)
        soon = (datetime.now(UTC) + timedelta(minutes=1)).isoformat().replace("+00:00", "Z")
        app_bao.data["apps/wiki/key"] = {"data": {"value": "newest"}, "version": 1,
                                         "created": soon, "updated": soon}  # fmt: skip
        return result

    done = await secrets_carry.restore(rt, "j1", record, "all", do)
    assert app_bao.data["apps/wiki/key"]["data"] == {"value": "newest"}
    assert "value of the backup" not in str(done.get(NOTE, ""))


@pytest.mark.parametrize(("for_seconds", "written"), [(20, True), (600, False)])
async def test_a_short_failure_while_writing_back_is_tried_again(
    rt, app_bao, monkeypatch, for_seconds, written
):
    record, safety = await fleet(rt)
    later(app_bao)
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    write = secrets_carry.write_back

    def not_yet(*args):
        if now[0] < for_seconds:
            raise openbao.Unavailable("no active node")
        return write(*args)

    monkeypatch.setattr(secrets_carry, "_clock", lambda: now[0])
    monkeypatch.setattr(secrets_carry, "_sleep", sleep)
    monkeypatch.setattr(secrets_carry, "write_back", not_yet)
    carried = secrets_carry.restore(rt, "j1", record, "all", restoring(rt, app_bao, safety, []))
    if written:
        await carried
        assert app_bao.data["apps/wiki/key"]["data"] == {"value": SECRET}
    else:
        with pytest.raises(RuntimeError, match="not written back"):
            await carried
        assert secrets_carry.WRITE_PATIENCE <= now[0] < secrets_carry.WRITE_PATIENCE + 10


async def test_a_refused_store_says_why_and_leaves_nothing_behind(rt, app_bao):
    """Also while the restored OpenBao is still sealed: the reason is the restore."""
    record, safety = await fleet(rt)
    later(app_bao)
    rt.store.put("app_access", "wiki", {"id": "wiki", "name": "wiki", "prefixes": ["apps/wiki/"]})
    plain = restoring(rt, app_bao, safety, [])
    await secretstore.save(rt, secretstore.load(rt).model_copy(update={"active": True}))

    def left():
        return [rt.store.list(kind) for kind in ("app_access", "app_value", "secret")]

    async def do(replacing):
        result = await plain(replacing)  # sealed from here on
        before, sent = left(), list(app_bao.data)
        with pytest.raises(openbao.Unavailable, match="being restored"):
            await appaccess.put_value(rt, "wiki", "fresh", "value", "late", 32, "ada")
        with pytest.raises(openbao.Unavailable, match="being restored"):
            secretstore.client(rt).put_policy("opstend-app-ci", "")
        assert left() == before and list(app_bao.data) == sent
        return result

    await secrets_carry.restore(rt, "j1", record, "all", do)
    await appaccess.put_value(rt, "wiki", "fresh", "value", "now", 32, "ada")  # at once
    assert app_bao.data["apps/wiki/fresh"]["data"] == {"value": "now"}
