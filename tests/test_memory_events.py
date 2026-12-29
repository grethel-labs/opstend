"""What was ended for lack of memory: kept once, bounded, and told about in one message."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.core.store import Store
from opstend.memory_guard import events

NOW = 1_798_500_000


@pytest.fixture(autouse=True)
def forget() -> None:
    events._older.clear()
    events._answered.clear()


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


def told(*found: dict[str, Any], doc: dict[str, Any] | None = None, now: int = NOW) -> Any:
    doc = {"id": "linux:a"} if doc is None else doc
    events._told(doc, list(found), now)
    store = Store()
    store.put(events.KIND, "linux:a", doc)
    return events.messages(store, lambda _: "nuc", "en", datetime.fromtimestamp(now, UTC))


def test_one_message_for_many_and_none_for_test_and_throwaway_work() -> None:
    (item,) = told(
        event(1, **{"class": "test"}), event(2, **{"class": "throwaway"}),
        event(3, **{"class": "production"}), event(4, **{"class": "unknown"}),
    )  # fmt: skip
    assert "2" in item.title and "nuc" in item.title and "p3" in item.detail
    assert "p1" not in item.detail


def test_the_limit_of_one_part_is_not_called_a_full_machine() -> None:
    (item,) = told(event(3, limit=True, **{"class": "production"}))
    assert "its own memory limit" in item.detail


def test_one_that_keeps_hitting_its_limit_is_told_once_in_six_hours() -> None:
    doc: dict[str, Any] = {"id": "linux:a"}
    again = {"limit": True, "name": "leak"}
    (first,) = told(event(1, **again), doc=doc)
    for n in range(2, 15):
        at = NOW + n * 300
        assert told(event(n, at, **again), doc=doc, now=at)[-1].id == first.id
    later = NOW + events.AGAIN + 60
    newest = told(event(20, later, **again), doc=doc, now=later)[0]
    assert newest.id != first.id and "13 more since" in newest.detail
    assert "14" in newest.title


def test_another_application_and_a_full_machine_speak_at_once() -> None:
    doc: dict[str, Any] = {"id": "linux:a"}
    real = {"class": "production"}
    told(event(1, limit=True, name="leak", **real), doc=doc)
    assert len(told(event(2, limit=True, name="other", **real), doc=doc, now=NOW + 1)) == 2
    assert len(told(event(3, name="leak", **real), doc=doc, now=NOW + 2)) == 3


def test_a_nameless_entry_never_holds_back_a_real_one() -> None:
    # A broken log line has no name; it must not stand for "the machine is full".
    doc: dict[str, Any] = {"id": "linux:a"}
    told(event(1, name="", **{"class": None}), doc=doc)
    found = told(
        event(2, NOW + 1200, name="db", **{"class": "production"}), doc=doc, now=NOW + 1200
    )
    assert len(found) == 2 and "db" in found[0].detail


def test_a_nameless_entry_does_not_hold_back_an_unknown_one_either() -> None:
    doc: dict[str, Any] = {"id": "linux:a"}
    told(event(1, name="", **{"class": None}), doc=doc)
    assert len(told(event(2, NOW + 60), doc=doc, now=NOW + 60)) == 2


def test_many_different_names_make_one_message_an_hour_and_are_counted_later() -> None:
    doc: dict[str, Any] = {"id": "linux:a"}
    for n in range(30):
        at = NOW + n * 100
        found = told(event(n, at, **{"class": "unknown"}), doc=doc, now=at)
    assert len(found) == 1
    later = NOW + 3700
    newest = told(event(99, later, **{"class": "unknown"}), doc=doc, now=later)[0]
    assert "29 more since" in newest.detail and "30" in newest.title


def test_a_production_application_twice_is_told_once_and_counted_in_the_next() -> None:
    doc: dict[str, Any] = {"id": "linux:a"}
    db = {"name": "db", "class": "production"}
    told(event(1, **db), doc=doc)
    assert len(told(event(2, NOW + 3600, **db), doc=doc, now=NOW + 3600)) == 1
    later = NOW + events.AGAIN + 60
    assert "1 more since" in told(event(3, later, **db), doc=doc, now=later)[0].detail


def test_what_a_first_look_finds_from_days_ago_is_not_announced() -> None:
    assert told(event(1, NOW - 3 * 86400)) == []


def test_a_hundred_in_one_second_are_new_only_once() -> None:
    store = Store()
    found = [event(n, NOW - 5) for n in range(1, 101)]
    wrote, said = look(store, found)
    assert len(wrote) == 1 and len(said) == 1
    assert look(store, list(reversed(found)), NOW + 300) == [[], []]


def test_the_first_line_passing_out_of_view_does_not_make_it_new() -> None:
    store = Store()
    early = {"actor": "earlyoom"}
    look(store, [event(1, NOW - 60, **early)])
    assert look(store, [event(1, NOW - 54, **early)], NOW + 300) == [[], []]


def test_it_asks_only_from_where_it_last_heard() -> None:
    asked: list[Any] = []

    async def run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        asked.append((argv, json.loads(kwargs["input_data"])["since"]))
        return SimpleNamespace(code=0, stdout='{"events": []}')

    for now in (NOW, NOW + 300):
        asyncio.run(events.keep(Store(), {"linux:a": SimpleNamespace(run=run)}, print, print, now))
    assert asked == [(events.NEW, NOW - events.FOR), (events.NEW, NOW - events.EDGE)]


def test_an_older_agent_is_asked_for_everything_once_an_hour_at_most() -> None:
    asked: list[list[str]] = []

    async def run(argv: list[str], **_: Any) -> SimpleNamespace:
        asked.append(argv)
        if argv == events.NEW:
            raise PermissionError("not on the list")
        return SimpleNamespace(code=0, stdout='{"events": []}')

    for minutes in range(0, 120, 5):
        asyncio.run(
            events.keep(
                Store(), {"linux:a": SimpleNamespace(run=run)}, print, print, NOW + minutes * 60
            )
        )
    assert asked == [events.NEW, events.FACTS] * 2


def test_a_name_the_machine_forgot_is_taken_from_what_was_kept() -> None:
    store = Store()
    look(store, [event(1, actor="earlyoom")])
    (found,) = events.named(store, "linux:a", [event(1, actor="earlyoom", name="", rss_mb=0)])
    assert (found["name"], found["rss_mb"]) == ("p1", 100)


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
    (item,) = told(
        event(2, NOW - 10, **{"class": "unknown"}), event(1, NOW - 86400, **{"class": "unknown"})
    )
    assert item.title.startswith("1 process was") and "p1" not in item.detail


def test_the_message_names_what_held_the_memory_before() -> None:
    held = [
        {"kind": "vm", "id": "104", "name": "mail", "mb": 12288, "vram_mb": 0,
         "grew_mb": 3072, "minutes": 55},
        {"kind": "lxc", "id": "200", "name": "", "mb": 2048, "vram_mb": 0,
         "grew_mb": 0, "minutes": 55},
    ]  # fmt: skip
    (message,) = told(event(1, held=held))
    assert (
        "Most memory before it: mail 12.0 GB (+3.0 GB in 55 min), lxc 200 2.0 GB" in message.detail
    )
    (message,) = told(event(1))
    assert "What held the memory before it is not known." in message.detail
    (message,) = told(event(1, limit=True))
    assert "held the memory" not in message.detail and "Most memory" not in message.detail


def test_a_fresh_look_keeps_what_was_known_to_have_held_it() -> None:
    store = Store()
    held = [{"kind": "vm", "id": "1", "name": "a", "mb": 1, "vram_mb": 0,
             "grew_mb": None, "minutes": None}]  # fmt: skip
    look(store, [event(1, held=held)])
    (fresh,) = events.named(store, "linux:a", [event(1)]) or []
    assert fresh["held"] == held
