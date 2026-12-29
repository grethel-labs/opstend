"""What the leading node says of each copy outside when a repository there is damaged
(#1128): affected, not touched by the damage found, or not to be told."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.disaster import copies
from opstend.workloads import locations, outside_damage, thinning
from test_backups import BID, a_location, storage_lab

OTHER = "b0123456789a"
NEW = "ab12" * 16  # what the fake storage answers a push with
OLD = "cd34" * 16
OLDER = "ef56" * 16
TREE = "9876" * 16


def damaged(*affected: str) -> dict[str, Any]:
    return {"kind": "damaged", "reason": "Fatal: repository contains errors",
            "affected": list(affected)}  # fmt: skip


UNPLACED = {"kind": "damaged", "reason": "error loading index", "affected": None}


async def lab(held: list[Any], *, op: str = "forget", place=None, features=()):
    answers = {op: [(0, {"kept": [], "held": why}) for why in held]}
    store, record, ops, keeper = await storage_lab(place or a_location("l1"), **answers)
    record.outside = {"l1": {"state": "copied", "snapshot": OLD}}
    store.put("backup", record.id, record)
    second = record.model_copy(update={"id": OTHER}, deep=True)
    second.outside = {"l1": {"state": "copied", "snapshot": OLDER}}
    store.put("backup", second.id, second)
    third = record.model_copy(update={"id": "c" * 12}, deep=True)
    third.outside = {}
    store.put("backup", third.id, third)
    if features:
        node = store.get("node", "node-b")
        node["features"] = list(features)
        store.put("node", "node-b", node)
    return store, ops, keeper, third.id


def marks(store) -> dict[str, str]:
    found = {}
    for doc in store.list("backup"):
        copy = (doc.get("outside") or {}).get("l1") or {}
        found[doc["id"]] = copy.get("damage", "")
    return found


async def test_damage_marks_every_copy_there_and_a_new_untouched_one_passes():
    store, ops, _keeper, new = await lab([damaged(OLD)])

    await ops.push_outside(new, "l1")

    assert marks(store) == {BID: "affected", OTHER: "untouched", new: "untouched"}


async def test_a_new_copy_that_is_affected_does_not_succeed():
    store, ops, _keeper, new = await lab([damaged(NEW)])

    with pytest.raises(RuntimeError, match="lacks data"):
        await ops.push_outside(new, "l1")

    assert marks(store)[new] == "affected" and marks(store)[BID] == "untouched"


async def test_damage_no_copy_can_be_told_from_leaves_the_extent_unknown():
    store, ops, _keeper, new = await lab([UNPLACED])

    with pytest.raises(RuntimeError, match="cannot be told"):
        await ops.push_outside(new, "l1")

    assert set(marks(store).values()) == {"unknown"}


async def test_an_older_machine_that_names_nothing_leaves_the_extent_unknown():
    store, ops, _keeper, new = await lab([{"kind": "damaged", "reason": "errors"}])

    await ops.push_outside(new, "l1")  # as before: it cannot say which copies

    assert set(marks(store).values()) == {"unknown"}


async def test_a_passing_check_clears_all_but_what_was_found_affected():
    store, ops, _keeper, new = await lab([damaged(OLD), None])
    await ops.push_outside(new, "l1")

    await ops.push_outside(new, "l1")

    assert marks(store) == {BID: "affected", OTHER: "", new: ""}


async def test_a_check_that_could_not_be_made_changes_no_mark():
    store, ops, _keeper, new = await lab([damaged(OLD), {"kind": "unchecked", "reason": "locked"}])
    await ops.push_outside(new, "l1")

    await ops.push_outside(new, "l1")

    assert marks(store)[BID] == "affected" and marks(store)[OTHER] == "untouched"


async def test_every_copy_is_checked_after_it_is_sent():
    _store, ops, keeper, new = await lab([None])

    await ops.push_outside(new, "l1")

    assert [a["held"] for a in keeper.sent if a["op"] == "forget"] == [True]


async def test_where_nothing_is_cleared_the_copy_is_still_checked():
    place = a_location("l1", append_only=True)
    store, ops, keeper, new = await lab(
        [damaged(OLD)], op="sound", place=place, features=[outside_damage.FEATURE]
    )

    await ops.push_outside(new, "l1")

    assert "forget" not in [a["op"] for a in keeper.sent]
    assert marks(store)[BID] == "affected"


async def test_a_machine_that_cannot_check_alone_is_not_asked_to():
    place = a_location("l1", append_only=True)
    _store, ops, keeper, new = await lab([], op="sound", place=place)

    await ops.push_outside(new, "l1")

    assert not [a for a in keeper.sent if a["op"] in ("sound", "forget")]


async def test_the_tree_of_a_copy_is_kept_held_against_it_and_shown_to_nobody():
    store, record, ops, keeper = await storage_lab(
        a_location("l1"), push=[(0, {"snapshot": NEW, "tree": TREE})]
    )

    await ops.push_outside(BID, "l1")
    await ops.verify_outside(BID, "l1")

    [asked] = [a for a in keeper.sent if a["op"] == "verify" and a["what"] == "app"]
    assert asked["expect"]["tree"] == TREE
    kept = store.get("backup", record.id)["outside"]
    assert kept["l1"]["tree"] == TREE
    assert TREE not in str(outside_damage.shown(kept))


def test_a_copy_of_the_state_that_is_affected_does_not_count_as_readable():
    assert outside_damage.whole({"state": "copied"})
    assert outside_damage.whole({"state": "copied", "damage": "untouched"})
    assert not outside_damage.whole({"state": "copied", "damage": "affected"})
    assert not outside_damage.whole({"state": "copied", "damage": "unknown"})
    assert not outside_damage.whole({"state": "failed"})
    read_back = {"state": "copied", "verify_failed": {"damaged": True}}
    assert not outside_damage.whole(read_back)
    # A check of a damaged repository stops before the copy is read: what the damage does
    # not touch is not called broken by that.
    assert outside_damage.whole({**read_back, "damage": "untouched"})


def test_applications_without_a_complete_copy_outside_are_named():
    records = [
        {"workload_id": "a", "outside": {"l1": {"state": "copied", "damage": "affected"}}},
        {"workload_id": "a", "outside": {"l1": {"state": "copied", "damage": "unknown"}}},
        {"workload_id": "b", "outside": {"l1": {"state": "copied", "damage": "affected"}}},
        {"workload_id": "b", "outside": {"l2": {"state": "copied"}}},
        {"workload_id": "c", "outside": {}},
    ]

    assert outside_damage.lacking(records) == ["a"]


def test_the_copy_of_the_state_in_a_damaged_place_is_not_called_readable():
    place = SimpleNamespace(id="l1", name="Place")
    kept = {"state": "copied", "damage": "affected"}

    problem, checking = copies._readable_outside([place], {"l1": kept})

    assert "damaged" in problem and not checking


async def test_what_is_held_at_a_place_names_the_applications_it_touches():
    store, ops, _keeper, new = await lab([damaged(OLD)])

    await ops.push_outside(new, "l1")

    [said] = thinning.told(store)
    assert "Notes" in said.detail


async def test_damage_found_where_nothing_is_removed_is_told_as_such():
    place = a_location("l1", append_only=True)
    store, ops, _keeper, new = await lab(
        [damaged(OLD), None], op="sound", place=place, features=[outside_damage.FEATURE]
    )

    await ops.push_outside(new, "l1")

    [said] = thinning.told(store)
    assert "damaged" in said.title and "Notes" in said.detail
    assert "removed" not in said.detail

    await ops.push_outside(new, "l1")

    assert thinning.told(store) == []


async def test_what_was_said_of_another_copy_while_one_is_sent_stays(monkeypatch):
    store, ops, _keeper, _new = await lab([])
    real = ops.storage_call

    async def marked_meanwhile(runner, loc, op, **more):
        if op == "push":
            doc = store.get("backup", BID)
            doc["outside"]["l9"] = {"state": "copied", "snapshot": OLD, "damage": "affected"}
            store.put("backup", BID, doc)
        return await real(runner, loc, op, **more)

    monkeypatch.setattr(ops, "storage_call", marked_meanwhile)

    await ops.push_outside(BID, "l1")

    assert store.get("backup", BID)["outside"]["l9"]["damage"] == "affected"


async def test_a_copy_read_back_whole_from_a_damaged_place_says_so():
    store, record, ops, keeper = await storage_lab(a_location("l1"))
    record.outside = {"l1": {"state": "copied", "snapshot": OLD, "damage": "untouched"}}
    store.put("backup", record.id, record)
    second = record.model_copy(update={"id": OTHER}, deep=True)
    second.outside = {"l1": {"state": "copied", "snapshot": OLDER}}
    store.put("backup", second.id, second)
    found = {"snapshot": NEW, "checked": ["every file read"],
             "store_damaged": {"affected": [OLDER]}}  # fmt: skip
    keeper.answers["verify"] = [(0, found)]

    done = await ops.verify_outside(BID, "l1")

    # What the job says of it: sound, although the storage there is not.
    assert done["damaged_place"] == locations.shown_name(store, ops.location("l1"))
    assert marks(store) == {BID: "read", OTHER: "affected"}
    assert "verify_failed" not in store.get("backup", BID)["outside"]["l1"]


@pytest.mark.parametrize("kind, offered", [("s3", True), ("internxt", False)])
async def test_a_copy_that_does_not_read_back_points_to_the_new_folder_where_there_is_one(
    kind, offered
):
    place = a_location("l1").model_copy(update={"kind": kind})
    store, record, ops, keeper = await storage_lab(place)
    record.outside = {"l1": {"state": "copied", "snapshot": OLD}}
    store.put("backup", record.id, record)
    rules = {"backup": {"targets": [{"location": "l1"}]}}
    store.set_meta(locations.RULES, json.dumps(rules))
    refusal = {"refused": "corrupt", "damage": {"affected": [OLD]},
               "said": "the copy may be damaged: ciphertext verification failed"}  # fmt: skip
    keeper.answers["verify"] = [(1, refusal)]

    with pytest.raises(RuntimeError) as caught:
        await ops.verify_outside(BID, "l1")

    assert ("Start a new folder" in str(caught.value)) is offered
    assert "empty folder or bucket" in str(caught.value), "by hand it works too"


def test_what_was_read_back_whole_stays_so_until_the_damage_reaches_it():
    copy = {"state": "copied", "snapshot": OLD, "damage": "read"}

    assert outside_damage.whole(copy)
    assert outside_damage.mark(copy, damaged(OLDER))["damage"] == "read"
    assert outside_damage.mark(copy, UNPLACED)["damage"] == "read"
    assert outside_damage.mark(copy, damaged(OLD))["damage"] == "affected"
    assert "damage" not in outside_damage.mark(copy, None)
