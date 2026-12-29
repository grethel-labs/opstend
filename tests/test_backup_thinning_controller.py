"""What OpsTend keeps and does when a clearing says that nothing may be removed (#1128)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from opstend import actions, notify
from opstend.workloads import backups, thinning
from test_backups import BID, a_location, storage_lab

DAMAGED = {"kind": "damaged", "reason": "Fatal: repository contains errors"}


def forgets(keeper) -> list[dict[str, Any]]:
    return [asked for asked in keeper.sent if asked["op"] == "forget"]


async def test_a_damaged_place_is_kept_in_mind_until_a_clearing_passes():
    answers = [(0, {"kept": [], "held": DAMAGED}), (0, {"kept": [], "held": None})]
    store, _record, ops, keeper = await storage_lab(a_location("l1"), forget=answers)

    await ops.push_outside(BID, "l1")
    assert thinning.entries(store)["l1|notes"]["kind"] == "damaged"

    await ops.push_outside(BID, "l1")
    assert forgets(keeper)[-1]["held"] is True, "looked at again, even with nothing due"
    assert thinning.entries(store) == {}


async def test_nothing_is_cleared_where_a_copy_read_back_was_not_what_was_stored():
    store, record, ops, keeper = await storage_lab(a_location("l1"))
    failed = {"at": "2026-12-29T01:00:00+00:00", "error": "it differs", "damaged": True}
    record.outside = {"l1": {"state": "copied", "snapshot": "aa11" * 16, "verify_failed": failed}}
    store.put("backup", record.id, record)

    await ops._thin_outside(keeper, ops.location("l1"), "notes", "node-b")

    assert not forgets(keeper)
    assert thinning.entries(store)["l1|notes"]["kind"] == "copy"


@pytest.mark.parametrize("by_rule", [True, False])
async def test_only_a_person_removes_a_backup_from_a_damaged_local_repository(
    monkeypatch, by_rule: bool
):
    store, record, ops, _keeper = await storage_lab(a_location("l1"))
    await ops.key(record.workload_id, create=True)
    asked: list[dict[str, Any]] = []

    async def kept(_runner, op, _key, **fields):
        asked.append(fields)
        return {"deleted": False, "forgotten": 0, "held": DAMAGED} if fields.get("rule") else {}

    monkeypatch.setattr(backups, "store_call", kept)

    if by_rule:
        await ops.discard(record.id)
        assert store.get("backup", record.id), "the record stays with its data"
        assert thinning.entries(store)["|notes"]["kind"] == "damaged"
    else:
        await ops.delete(record.id)
        assert store.get("backup", record.id) is None
    assert bool(asked[0].get("rule")) is by_rule


async def held_in(store, location: str, application: str, why: dict[str, str]) -> None:
    async def write(command):
        return store.apply(command)

    await thinning.note(write, store, location, application, why)


async def test_what_is_held_is_said_with_what_to_do_once_per_place_until_it_passes():
    store, _record, _ops, _keeper = await storage_lab(a_location("l1"))
    await held_in(store, "l1", "notes", DAMAGED)
    await held_in(store, "l1", "", DAMAGED)
    await held_in(store, "", "notes", DAMAGED)
    await held_in(store, "gone", "notes", DAMAGED)

    said = thinning.told(store)

    by = {(s.location, s.application): s for s in said}
    assert len(said) == 2 and set(by) == {("", "notes"), ("l1", "")}
    assert all("Kept sound" in s.detail for s in said)
    assert "Place l1" in by[("l1", "")].title and "Notes" in by[("", "notes")].title
    assert all(DAMAGED["reason"] == s.reason for s in said)


async def test_a_passing_hindrance_reaches_the_phone_only_after_a_week():
    store, _record, _ops, _keeper = await storage_lab(a_location("l1"))
    await held_in(store, "l1", "notes", {"kind": "unchecked", "reason": "locked"})
    now = datetime.now(UTC)

    assert notify.thinning_items(store, "en", now) == []
    [item] = notify.thinning_items(store, "en", now + timedelta(days=8))
    assert item.path == "/settings?tab=storage" and "locked" not in item.detail


async def test_damage_reaches_the_phone_at_once_and_again_each_week():
    store, _record, _ops, _keeper = await storage_lab(a_location("l1"))
    await held_in(store, "", "notes", DAMAGED)
    now = datetime.now(UTC)

    [item] = notify.thinning_items(store, "en", now)

    assert item.path == "/apps/notes" and item.renew == timedelta(days=7)
    assert DAMAGED["reason"] not in item.detail, "no logs go to a phone"


async def test_deleting_from_a_damaged_repository_is_warned_about():
    store, record, _ops, _keeper = await storage_lab(a_location("l1"))
    said = actions.descriptions(store)["workload.delete_backup"][1]
    asked = {"workload": "notes", "backup": record.id}
    assert "everything" not in said(asked)

    await held_in(store, "", "notes", DAMAGED)

    assert "may be the last one from which everything can be restored" in said(asked)


@pytest.mark.parametrize(
    ("said", "damaged"),
    [
        (
            "a/kuma.db: ReadFull(<data/e49920d00f>): open .repository/data/e4/e499: no such file",
            True,
        ),
        ("Fatal: unable to open repository: permission denied", False),
    ],
)
async def test_a_backup_that_cannot_be_read_from_a_damaged_repository_says_what_to_do(
    said: str, damaged: bool
):
    class Keeper:
        async def run(self, argv, **_):
            return type("R", (), {"code": 1, "stdout": "", "stderr": said})()

    with pytest.raises(RuntimeError) as failed:
        await backups.store_call(Keeper(), "open", "k" * 24, workload="notes", backup=BID)

    words = str(failed.value)
    assert said[-40:] in words, "what restic said stays"
    assert ("is damaged" in words and "outside the fleet" in words) is damaged
