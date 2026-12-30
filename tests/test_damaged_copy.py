"""A damaged repository outside the fleet: said once per place, and bringing a copy back
from it says in words what happened and where else there are copies."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from opstend.selfmanage import backups as planner
from opstend.workloads import locations, outside
from opstend.workloads.backups import Backup
from test_backups import app
from test_dr_verify import RESTIC_DAMAGED, WHERE, Damaged, ops

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def copy(damaged: bool) -> dict:
    failed = {"at": NOW.isoformat(), "error": "damaged", "damaged": damaged}
    return {"state": "copied", "snapshot": "aa11" * 16, "verify_failed": failed}


def found(damaged: bool):
    workloads = [app(id=name, name=name).model_dump(mode="json") for name in ("one", "two")]
    records = [
        Backup(
            id=f"{index:012d}",
            workload_id=name,
            name=name,
            state="complete",
            kind="manual",
            host_id="linux:a",
            stored_on="linux:a",
            node_id="a",
            created_at=NOW,
            outside={"l1": copy(damaged)},
        ).model_dump(mode="json")
        for index, name in enumerate(("one", "two"))
    ]
    made = planner.propose(
        workloads, records, NOW, "UTC", str, backup_targets=[("l1", "the cellar", {"a"})]
    )
    return [p for p in made if p.urgent]


def test_a_damaged_place_is_said_once_not_once_per_application():
    only = found(damaged=True)
    assert [p.key for p in only] == ["offsite-damaged:l1"]
    assert "the cellar" in only[0].title and only[0].target == "storage/l1"


def test_other_failed_checks_still_name_each_application():
    assert [p.target for p in found(damaged=False)] == ["workload/one", "workload/two"]


async def test_what_a_check_found_is_marked_as_damage():
    made, _ = ops(Damaged())
    with pytest.raises(RuntimeError):
        await made.verify_outside("0123456789ab", "l1")
    assert made.record("0123456789ab").outside["l1"]["verify_failed"]["damaged"] is True


class CannotFetch(Damaged):
    async def run(self, argv, **kwargs):
        self.said, self.kind = RESTIC_DAMAGED, "damaged"
        kwargs["input_data"] = kwargs["input_data"].replace(b'"fetch"', b'"verify"')
        return await super().run(argv, **kwargs)


@pytest.mark.parametrize(
    ("elsewhere", "words"),
    [(True, "also has copies in: l2"), (False, "no copy in another storage location")],
)
async def test_bringing_back_a_damaged_copy_says_where_else_there_are_copies(
    elsewhere: bool, words: str
):
    made, _ = ops(CannotFetch())
    record = made.record("0123456789ab")
    record.outside = {"l1": {"state": "copied", "to": WHERE, "snapshot": "aa11" * 16}}
    if elsewhere:
        record.outside["l2"] = {"state": "copied", "to": WHERE, "snapshot": "cc33" * 16}
    await made.save(record)
    made.side = lambda host: [type("S", (), {"runner": CannotFetch()})()]  # type: ignore
    with pytest.raises(RuntimeError) as failed:
        await made.fetch_outside("notes", "aa11" * 16, "n", "l1")
    said = str(failed.value)
    assert "is damaged" in said and words in said and "github" not in said


async def test_places_of_one_address_are_told_apart():
    made, store = ops(CannotFetch())
    for loc_id, kind, target in (
        ("l1", "sftp", {"host": "10.0.0.5", "user": "u", "path": "/srv", "port": 22}),
        ("l2", "s3", {"endpoint": "http://10.0.0.5:3900", "bucket": "b"}),
    ):
        doc = {**store.get(locations.KIND, loc_id), "name": "10.0.0.5"}
        store.put(locations.KIND, loc_id, {**doc, "kind": kind, "target": target})
    record = made.record("0123456789ab")
    record.outside = {
        loc: {"state": "copied", "to": WHERE, "snapshot": "aa11" * 16} for loc in ("l1", "l2")
    }
    await made.save(record)
    said = made._damaged_copy("notes", made.location("l1"))
    assert "10.0.0.5 (u@10.0.0.5:/srv) is damaged" in said
    assert "also has copies in: 10.0.0.5 (http://10.0.0.5:3900/b)." in said
    targets = locations.push_targets(store, {"n"})
    assert len({name for _, name, _ in targets}) == len(targets)


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("webdav", {"url": "https://me:Sesame@dav.example.com/x?token=Sesame#Sesame", "path": "p"}),
        ("s3", {"endpoint": "https://AK:Sesame@s3.example.com", "bucket": "b"}),
        ("s3", {"endpoint": "https://:Sesame@s3.example.com", "bucket": "b"}),
        ("rest", {"url": "https://me:Sesame@rest.example.com:8000", "path": "p"}),
        ("rclone", {"type": "s3", "path": "p", "secret_access_key": "Sesame", "pass": "Sesame"}),
        ("internxt", {"email": "a@example.com", "path": "p", "password": "Sesame"}),
    ],
)
def test_no_login_is_said_with_the_address_of_a_place(kind: str, target: dict):
    _, store = ops(Damaged())
    for loc_id in ("l1", "l2"):
        doc = {**store.get(locations.KIND, loc_id), "name": "same"}
        if loc_id == "l1":
            doc |= {"kind": kind, "target": target}
        store.put(locations.KIND, loc_id, doc)
    said = locations.shown_name(store, locations.get(store, "l1"))
    assert said.startswith("same (") and "Sesame" not in said


async def test_the_places_a_copy_follows_to_are_told_apart():
    made, store = ops(Damaged())
    for loc_id, bucket in (("l1", "a"), ("l2", "b")):
        doc = {**store.get(locations.KIND, loc_id), "name": "10.0.0.5"}
        doc["target"] = {"endpoint": "http://10.0.0.5:3900", "bucket": bucket}
        store.put(locations.KIND, loc_id, doc)
    w = app(backup={"outside": "all"}).model_dump(mode="json")
    store.apply({"op": "put", "kind": "workload", "id": "notes", "data": w})
    store.set_meta("policy", json.dumps({"autonomy": {"backup": "auto"}}))
    rules = {"backup": {"targets": [{"location": "l1"}, {"location": "l2"}]}}
    store.set_meta(locations.RULES, json.dumps(rules))
    assert made._copy_follows(made.record("0123456789ab")) == [
        "10.0.0.5 (http://10.0.0.5:3900/a)",
        "10.0.0.5 (http://10.0.0.5:3900/b)",
    ]


@pytest.mark.parametrize(
    ("kind", "words"), [("incomplete", "is incomplete"), ("gone", "no such copy in")]
)
async def test_a_copy_that_is_not_brought_back_says_why_in_the_users_language(
    monkeypatch, kind: str, words: str
):
    made, _ = ops(CannotFetch())
    made.side = lambda host: [type("S", (), {"runner": CannotFetch()})()]  # type: ignore

    async def refuse(*args, **kwargs):
        raise outside.Refused("there is no such copy", kind)

    monkeypatch.setattr(made, "storage_call", refuse)
    with pytest.raises(RuntimeError, match=words):
        await made.fetch_outside("notes", "aa11" * 16, "n", "l1")
