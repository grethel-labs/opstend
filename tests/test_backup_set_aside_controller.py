"""What the leading node does about a repository set aside, and about a keeping host too
old to check (#1128)."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from opstend import actions, notify
from opstend.adapters.runner import Result
from opstend.workloads import backup_ops, backups, set_aside, thinning
from test_backups import BID, a_location, storage_lab

NAME = ".repository-damaged-20261229T010000Z"
OTHER = "b0123456789a"


def found(*only: str) -> dict[str, Any]:
    return {"name": NAME, "bytes": 5_000_000, "backups": list(only)}


def keeping(monkeypatch, answer=None) -> list[dict[str, Any]]:
    asked: list[dict[str, Any]] = []

    async def kept(_runner, op, _key, **fields):
        asked.append({"op": op, **fields})
        return answer(op, fields) if answer else {}

    monkeypatch.setattr(backups, "store_call", kept)
    return asked


async def lab_with_two():
    """Notes keeps the backup of the fixture and a second one on node b."""
    store, record, ops, keeper = await storage_lab(a_location("l1"))
    second = record.model_copy(update={"id": OTHER})
    store.put("backup", second.id, second)
    await ops.key("notes", create=True)
    audited: list[tuple[Any, ...]] = []
    ops.audit = lambda *entry, **named: audited.append((entry, named))
    return store, record, ops, keeper, audited


def features(store, node: str, *named: str) -> None:
    doc = store.get("node", node)
    doc["features"] = list(named)
    store.put("node", node, doc)


@pytest.mark.parametrize(
    ("said", "words"),
    [
        ("damaged-again: the repository of these backups is damaged again", "probably failing"),
        ("damaged-no-room: not enough room", "Make room"),
    ],
)
async def test_a_refused_fresh_start_is_said_with_what_to_do(said: str, words: str):
    class Keeper:
        async def run(self, argv, **_):
            return type("R", (), {"code": 1, "stdout": "", "stderr": f"opstend: {said}"})()

    with pytest.raises(RuntimeError) as failed:
        await backups.store_call(Keeper(), "commit", "k" * 24, workload="notes", backup=BID)

    assert words in str(failed.value) and "damaged-" not in str(failed.value)


async def test_what_was_set_aside_is_kept_in_mind_recorded_once_and_told(monkeypatch):
    store, record, ops, _keeper, audited = await lab_with_two()
    storage = ops.storage(record)
    w = ops.workload("notes")

    await ops.tidy(w, storage, "k" * 24, [{"set_aside": found(BID)}])
    await ops.tidy(w, storage, "k" * 24, [{"set_aside": found(BID)}])

    assert len(audited) == 1
    (actor, action, target), _named = audited[0]
    assert (actor, action, target) == ("opstend", "backup.repository_set_aside", "workload/notes")
    assert "k" * 24 not in json.dumps(audited[0], default=str)
    [said] = set_aside.told(store)
    assert (said.application, said.node, said.name) == ("notes", "node-b", NAME)
    assert "5.0 MB" in said.detail and "1 backup" in said.detail
    [item] = notify.set_aside_items(store, "en")
    assert item.about == NAME and item.path == "/apps/notes" and item.renew is None


async def test_the_survey_says_what_is_still_there(monkeypatch):
    store, _record, ops, _keeper, audited = await lab_with_two()
    held: list[dict[str, Any]] = [found(BID)]
    keeping(  # node b keeps the backups; node a holds nothing
        monkeypatch,
        lambda op, f: (
            {"orphans": [], "aside": held if f.get("known") else []} if op == "survey" else {}
        ),
    )

    await ops.survey(set(), {}, time.monotonic())
    assert [s.name for s in set_aside.told(store)] == [NAME] and len(audited) == 1

    held.clear()
    await ops.survey(set(), {}, time.monotonic())
    assert set_aside.told(store) == []


async def test_a_rule_leaves_what_is_only_set_aside_and_goes_on(monkeypatch):
    store, record, ops, _keeper, _audited = await lab_with_two()
    keeping(
        monkeypatch,
        lambda op, f: {"deleted": False, "aside": True} if f.get("backup") == BID else {},
    )

    assert await ops.discard(record.id) is False
    assert store.get("backup", record.id), "the record stays with its data"
    assert thinning.entries(store) == {}
    await ops.discard(OTHER)
    assert store.get("backup", OTHER) is None


async def test_a_person_deletes_what_was_set_aside_with_the_backups_only_there(monkeypatch):
    store, record, ops, _keeper, _audited = await lab_with_two()
    await ops.tidy(ops.workload("notes"), ops.storage(record), "", [{"set_aside": found(BID)}])
    asked = keeping(monkeypatch)
    params = {"workload": "notes", "node": "node-b", "aside": NAME}
    said = actions.descriptions(store)["workload.delete_set_aside"][1](params)
    assert "Notes" in said and "1 backup" in said and f"{record.created_at:%Y-%m-%d}" in said

    await ops.delete_set_aside("notes", "node-b", NAME)

    assert [(a["op"], a["name"]) for a in asked] == [("drop_aside", NAME)]
    assert store.get("backup", record.id) is None and store.get("backup", OTHER)
    assert set_aside.told(store) == []


async def test_nothing_is_removed_from_what_is_not_known_as_set_aside(monkeypatch):
    _store, _record, ops, _keeper, _audited = await lab_with_two()
    asked = keeping(monkeypatch)
    with pytest.raises(RuntimeError, match="no longer"):
        await ops.delete_set_aside("notes", "node-b", NAME)
    assert not asked


async def test_a_keeping_host_too_old_to_check_loses_nothing_by_rule(monkeypatch):
    store, record, ops, keeper, _audited = await lab_with_two()
    features(store, "node-b", "fence")
    asked = keeping(monkeypatch)

    await ops.discard(record.id)
    await ops._thin_outside(keeper, ops.location("l1"), "notes", "node-b")

    assert not asked and not [a for a in keeper.sent if a["op"] == "forget"]
    assert store.get("backup", record.id)
    [said] = thinning.told(store)
    assert said.kind == "outdated" and "updated" in said.detail
    now = datetime.now(UTC)
    assert notify.thinning_items(store, "en", now + timedelta(hours=23)) == []
    [item] = notify.thinning_items(store, "en", now + timedelta(days=2))
    assert item.path == "/apps/notes"


async def test_the_page_says_an_old_keeping_host_at_once_until_it_is_updated(monkeypatch):
    store, _record, ops, _keeper, _audited = await lab_with_two()
    features(store, "node-b", "fence")
    keeping(monkeypatch, lambda op, _f: {"orphans": []})
    asked_last: dict[tuple[str, str], float] = {}

    await ops.survey(set(), asked_last, time.monotonic())
    assert [s.kind for s in thinning.told(store)] == ["outdated"]

    features(store, "node-b", "fence", set_aside.FEATURE)
    await ops.survey(set(), asked_last, time.monotonic())
    assert thinning.told(store) == []


async def test_a_person_still_deletes_on_an_old_keeping_host(monkeypatch):
    store, record, ops, _keeper, _audited = await lab_with_two()
    features(store, "node-b", "fence")
    asked = keeping(monkeypatch)
    await ops.delete(record.id)
    assert [a["op"] for a in asked] == ["delete"] and store.get("backup", record.id) is None


def test_this_version_says_it_checks():
    from opstend import runtime

    assert set_aside.FEATURE in runtime.FEATURES


@pytest.mark.parametrize("action", ["workload.backup", "workload.update", "workload.restore"])
async def test_the_job_that_set_something_aside_says_so_itself(action: str):
    _store, record, ops, _keeper, _audited = await lab_with_two()

    async def step(taking, _action, _params):
        await taking.tidy(
            taking.workload("notes"), taking.storage(record), "", [{"set_aside": found(BID)}]
        )
        return {"note": "Done.", "backup": BID}

    backend = SimpleNamespace(backup_ops=lambda *_: ops, _backup_step=step)

    done = await actions.LiveBackend._backup(backend, action, {"workload": "notes"})

    assert done["backup"] == BID and str(done["note"]).startswith("Done. ")
    assert "was damaged" in done["note"] and "kept aside" in done["note"]


async def test_a_job_that_set_nothing_aside_says_nothing_of_it():
    _store, _record, ops, _keeper, _audited = await lab_with_two()

    async def step(*_args):
        return {"backup": BID}

    backend = SimpleNamespace(backup_ops=lambda *_: ops, _backup_step=step)

    done = await actions.LiveBackend._backup(backend, "workload.backup", {"workload": "notes"})

    assert done == {"backup": BID}


async def test_gone_data_the_keeping_host_names_is_said_with_what_to_do():
    said = "data-gone: x/y: lchown /a: no such file or directory Fatal: There were 6 errors"

    class Keeper:
        async def run(self, argv, **_):
            return type("R", (), {"code": 1, "stdout": "", "stderr": f"opstend: {said}"})()

    with pytest.raises(RuntimeError) as failed:
        await backups.store_call(Keeper(), "open", "k" * 24, workload="notes", backup=BID)

    words = str(failed.value)
    assert "is damaged" in words and "There were 6 errors" in words
    assert "data-gone" not in words


async def test_gone_data_in_a_repository_set_aside_does_not_blame_todays():
    class Keeper:
        async def run(self, argv, **_):
            said = "opstend: data-gone-aside: Load(<data/12>) failed Fatal: There were 6 errors"
            return type("R", (), {"code": 1, "stdout": "", "stderr": said})()

    with pytest.raises(RuntimeError) as failed:
        await backups.store_call(Keeper(), "open", "k" * 24, workload="notes", backup=BID)

    words = str(failed.value)
    assert "kept aside" in words and "Load(<data/12>)" in words and "data-gone" not in words


async def test_the_copy_saved_before_a_restore_may_set_the_repository_aside(monkeypatch):
    """The application stays stopped for that copy; the restore goes on as ever."""
    store, _record, ops, _keeper, audited = await lab_with_two()
    asked = keeping(
        monkeypatch,
        lambda op, _f: {"snapshot": "s9", "set_aside": found(BID)} if op == "commit" else {},
    )

    result = await ops.restore(BID)

    assert "commit" in [a["op"] for a in asked]
    assert store.get("backup", result["safety_backup"])["state"] == "complete"
    assert store.get("workload", "notes")["state"] == "running"
    assert [s.name for s in set_aside.told(store)] == [NAME] and len(audited) >= 1


async def test_a_refused_fresh_start_is_kept_in_mind_until_a_person_checked(monkeypatch):
    store, _record, ops, _keeper, _audited = await lab_with_two()
    features(store, "node-b", set_aside.FEATURE, set_aside.ALLOWS)
    asked: list[str] = []
    refusing = True

    async def kept(_runner, op, _key, **_fields):
        asked.append(op)
        if op == "disk_checked":
            return {"ok": True}
        if op == "commit" and refusing:
            raise backups.DiskSuspect("damaged again")
        return {"snapshot": "ab12" * 16}

    monkeypatch.setattr(backups, "store_call", kept)
    with pytest.raises(RuntimeError):
        await ops.backup("notes")
    assert set_aside.suspected(store, "notes", "node-b")
    [shown] = set_aside.suspects(store)
    assert "Notes" in shown.title and "disk" in shown.detail

    refusing = False
    done = await ops.disk_checked("notes", "node-b")

    assert asked.index("disk_checked") < len(asked) - 1 - asked[::-1].index("commit")
    assert done["backup"] and set_aside.suspects(store) == []


async def test_the_disk_is_not_declared_checked_where_nothing_was_refused_or_too_old():
    store, _record, ops, _keeper, _audited = await lab_with_two()
    with pytest.raises(RuntimeError, match="nothing"):
        await ops.disk_checked("notes", "node-b")
    await set_aside.suspect(ops.write, store, "notes", "node-b")
    features(store, "node-b", set_aside.FEATURE)
    with pytest.raises(RuntimeError, match="older version"):
        await ops.disk_checked("notes", "node-b")
    assert set_aside.suspected(store, "notes", "node-b")


def test_this_version_can_be_told_that_the_disk_was_checked():
    from opstend import runtime

    assert set_aside.ALLOWS in runtime.FEATURES
    assert "workload.disk_checked" in actions.ADMIN_ONLY
    assert "workload.disk_checked" in actions.OWN_ENDPOINT


async def test_a_backup_stored_for_an_application_that_stays_down_ends_the_doubt(monkeypatch):
    store, _record, ops, _keeper, _audited = await lab_with_two()
    keeping(monkeypatch, lambda op, _f: {"snapshot": "ab12" * 16} if op == "commit" else {})

    async def stays_down(*_a):
        return ["notes-db"]

    monkeypatch.setattr(backups, "_not_up", stays_down)
    await set_aside.suspect(ops.write, store, "notes", "node-b")

    with pytest.raises(backups.NotUp):
        await ops.backup("notes")

    assert not set_aside.suspected(store, "notes", "node-b")


async def test_the_doubt_counts_only_while_that_machine_is_where_the_backups_go():
    """#1199: kept elsewhere meanwhile, the sentence would stay for good and the button
    would back up somewhere else."""
    store, record, ops, _keeper, _audited = await lab_with_two()
    features(store, "node-b", set_aside.FEATURE, set_aside.ALLOWS)
    await set_aside.suspect(ops.write, store, "notes", "node-b")
    [shown] = backup_ops.doubted(store, ops.workload("notes"))
    assert shown.node == "node-b"

    node = {**store.get("node", "node-b"), "id": "node-c", "name": "node-c"}
    node["host_id"] = "linux:c"
    store.put("node", "node-c", node)
    store.put("host", "linux:c", {**store.get("host", "linux:b"), "id": "linux:c"})
    newer = record.model_copy(update={"id": "cccccccccccc", "node_id": "node-c"})
    newer.created_at = record.created_at + timedelta(days=1)
    store.put("backup", newer.id, newer)

    assert backup_ops.doubted(store, ops.workload("notes")) == []
    with pytest.raises(RuntimeError, match="nothing"):
        await ops.disk_checked("notes", "node-b")


async def test_the_doubt_goes_with_an_application_removed_with_its_data():
    """A new application of the same name must not inherit it."""
    store, _record, ops, _keeper, _audited = await lab_with_two()
    await set_aside.suspect(ops.write, store, "notes", "node-b")
    await set_aside.suspect(ops.write, store, "other", "node-b")

    await set_aside.forget(ops.write, store, "notes", "node-b", "one-of-them")
    assert set_aside.suspected(store, "notes", "node-b"), "deleting a copy mends no disk"

    await set_aside.forget(ops.write, store, "notes")
    assert not set_aside.suspected(store, "notes", "node-b")
    assert set_aside.suspected(store, "other", "node-b")


async def refused(stderr: str) -> str:
    class Keeper:
        async def run(self, argv, **_kw):
            return Result(argv, 1, "", stderr)

    with pytest.raises(backups.DiskSuspect) as told:
        await backups.store_call(Keeper(), "commit", "key")
    return str(told.value)


async def test_the_refusal_names_the_way_out_and_does_not_say_itself_twice():
    said = await refused(
        "damaged-again: the repository of these backups is damaged again; the disk of this "
        "machine is probably failing"
    )
    assert "say so with the application's backups" in said
    assert "What was found" not in said


async def test_the_refusal_keeps_what_restic_found():
    said = await refused("damaged-again: pack 3f2a: does not exist")
    assert said.endswith("What was found: pack 3f2a: does not exist")


@pytest.mark.parametrize("checked", [False, True])
async def test_after_the_disk_was_checked_nobody_is_told_to_check_it(monkeypatch, checked):
    store, _record, ops, _keeper, _audited = await lab_with_two()
    features(store, "node-b", set_aside.FEATURE, set_aside.ALLOWS)

    def answer(op, _fields):
        if op == "commit":
            return {"snapshot": "ab12" * 16, "set_aside": found(BID)}
        return {"ok": True}

    keeping(monkeypatch, answer)
    if checked:
        await set_aside.suspect(ops.write, store, "notes", "node-b")
        await ops.disk_checked("notes", "node-b")
    else:
        await ops.backup("notes")

    [said] = ops.aside_said
    assert "kept aside" in said
    assert ("Check the disk" in said) != checked
