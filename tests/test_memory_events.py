"""What was ended for lack of memory: kept once, bounded, and told about in one message."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from opstend.core.store import Store
from opstend.memory_guard import events

NOW = 1_798_500_000


def event(pid: int, at: int = NOW - 60, **more: Any) -> dict[str, Any]:
    return {"at": at, "actor": "kernel", "pid": pid, "name": f"p{pid}", "rss_mb": 100,
            "hard": True, "limit": False, "group": None, **more}  # fmt: skip


def runner(found: list[dict[str, Any]] | None) -> Any:
    async def run(*_: object, **__: object) -> SimpleNamespace:
        return SimpleNamespace(code=0, stdout=json.dumps({"format": 1, "events": found}))

    return SimpleNamespace(run=run)


def look(store: Store, found: list[dict[str, Any]] | None, now: int = NOW) -> list[Any]:
    wrote: list[Any] = []
    said: list[Any] = []

    async def write(data: dict[str, Any]) -> None:
        wrote.append(data)
        store.put(data["kind"], data["id"], data["data"])

    def record(*args: object, **kwargs: object) -> None:
        said.append((args, kwargs))

    asyncio.run(events.keep(store, {"linux:a": runner(found)}, record, write, now))
    return [wrote, said]


def test_what_is_new_is_written_once_and_recorded_once() -> None:
    store = Store()
    wrote, said = look(store, [event(1), event(2, group={"kind": "vm", "id": "7",
                                                         "name": "x", "tags": []})])  # fmt: skip
    assert len(wrote) == 1 and len(said) == 1
    kept = store.get(events.KIND, "linux:a")["events"]
    assert [e["pid"] for e in kept] == [1, 2] and kept[1]["class"] == "unknown"
    assert look(store, [event(1), event(2)]) == [[], []]


def test_it_keeps_a_bounded_number_for_a_month() -> None:
    store = Store()
    look(store, [event(n, NOW - n) for n in range(1, 40)])
    assert len(store.get(events.KIND, "linux:a")["events"]) == events.MOST
    look(store, [event(99, NOW + 40 * 86400)], NOW + 40 * 86400)
    assert [e["pid"] for e in store.get(events.KIND, "linux:a")["events"]] == [99]


def test_one_message_for_many_and_none_for_test_and_throwaway_work() -> None:
    store = Store()
    store.put(events.KIND, "linux:a", {"id": "linux:a", "events": [
        {**event(1), "class": "test"}, {**event(2), "class": "throwaway"},
        {**event(3), "class": "production"}, {**event(4), "class": "unknown"},
    ]})  # fmt: skip
    (item,) = events.messages(store, lambda _: "nuc", "en", datetime.fromtimestamp(NOW, UTC))
    assert "2" in item.title and "nuc" in item.title and "p3" in item.detail
    assert "p1" not in item.detail


def test_the_limit_of_one_part_is_not_called_a_full_machine() -> None:
    store = Store()
    store.put(events.KIND, "linux:a", {"id": "linux:a", "events": [
        {**event(3, limit=True), "class": "production"}]})  # fmt: skip
    (item,) = events.messages(store, lambda _: "nuc", "en", datetime.fromtimestamp(NOW, UTC))
    assert "its own memory limit" in item.detail


def test_a_host_that_does_not_answer_changes_nothing() -> None:
    assert look(Store(), None) == [[], []]


def test_an_application_finds_what_was_ended_of_it() -> None:
    store = Store()
    of = {"kind": "container", "id": "abc", "name": "notes-web", "tags": []}
    vm = {"kind": "vm", "id": "7", "name": "x", "tags": ["wl-chat"]}
    look(store, [event(1, NOW - 100, group=of), event(2, NOW - 50, group=vm)])
    doc = {"id": "notes", "services": [{"name": "web"}]}
    assert events.of_workload(store, doc, NOW) == {
        "at": NOW - 100,
        "host": "linux:a",
        "limit": False,
    }
    assert events.of_workload(store, {"id": "chat"}, NOW) == {
        "at": NOW - 50, "host": "linux:a", "limit": False}  # fmt: skip
    assert events.of_workload(store, {"id": "other"}, NOW) is None
    assert events.of_workload(store, doc, NOW + 8 * 86400) is None


def test_a_later_message_counts_what_happened_then_not_all_of_the_days_before() -> None:
    store = Store()
    store.put(events.KIND, "linux:a", {"id": "linux:a", "events": [
        {**event(2, NOW - 10), "class": "unknown"}, {**event(1, NOW - 86400), "class": "unknown"},
    ]})  # fmt: skip
    (item,) = events.messages(store, lambda _: "nuc", "en", datetime.fromtimestamp(NOW, UTC))
    assert item.title.startswith("1 process was") and "p1" not in item.detail
