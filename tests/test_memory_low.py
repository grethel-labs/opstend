"""Two notices before memory runs out: little stays free, and guests are given more at
least than the host has (#568)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from opstend.adapters import proxmox
from opstend.core.models import (
    Guest,
    GuestKind,
    GuestState,
    Host,
    Observed,
    Platform,
    Resources,
    Usage,
    utcnow,
)
from opstend.core.store import Store
from opstend.memory_guard import low
from opstend.state import Fleet

HOST = "linux:a"
GB = 1024


def machine(store: Store, total_gb: float, available_gb: float, at: Any = None) -> None:
    total, available = int(total_gb * GB), int(available_gb * GB)
    host = Host(
        id=HOST, name="ada", platform=Platform.LINUX, address="192.0.2.1",
        capacity=Resources(memory_mb=total), usage=Usage(memory_mb=total - available),
        observed=Observed(source="linux-agent", observed_at=at or utcnow()),
    )  # fmt: skip
    store.put("host", HOST, host)


def facts(available_gb: float, arc_gb: float | None = None, groups: list | None = None) -> dict:
    memory = {"total_mb": 128 * GB, "available_mb": int(available_gb * GB), "gtt_used_mb": None}
    if arc_gb is not None:
        memory["arc_reclaimable_mb"] = int(arc_gb * GB)
    return {"format": 1, "memory": memory, "groups": groups or []}


class Watch:
    def __init__(self, store: Store, answer: dict | None = None) -> None:
        self.store, self.answer, self.asked = store, answer, 0
        self.start = utcnow()

    async def write(self, command: dict) -> None:
        self.store.apply(command)

    async def ask(self, host_id: str) -> dict | None:
        self.asked += 1
        return self.answer

    async def at(self, minutes: float, total_gb: float, available_gb: float) -> list[dict]:
        now = self.start + timedelta(minutes=minutes)
        machine(self.store, total_gb, available_gb, at=now)
        await low.watch(self.store, self.write, self.ask, now)
        return low.wanted(self.store)


GROUPS = [
    {"kind": "vm", "id": "100", "name": "ipa", "rss_mb": 8 * GB},
    {"kind": "service", "id": "a.service", "name": "a.service", "rss_mb": 30 * GB},
    {"kind": "lxc", "id": "101", "name": "", "rss_mb": 2 * GB},
    {"kind": "process", "id": "7", "name": "tiny", "rss_mb": 1},
]


def test_the_level_is_a_tenth_at_most_8_gb_and_small_hosts_keep_room():
    assert low.levels(128 * GB)[0] == 8 * GB
    assert low.levels(64 * GB)[0] == 64 * GB // 10
    assert low.levels(32 * GB)[0] == 4 * GB
    assert low.levels(4 * GB)[0] == 4 * GB // 5
    assert low.levels(128 * GB)[1] == 128 * GB // 50
    assert low.levels(4 * GB)[1] < low.levels(4 * GB)[0]


async def test_a_short_peak_says_nothing():
    w = Watch(Store(), facts(5))
    assert await w.at(0, 128, 5) == []
    assert await w.at(4, 128, 5) == []
    assert await w.at(5, 128, 40) == []
    assert await w.at(6, 128, 5) == [], "the five minutes start again"
    assert w.asked == 0, "nothing is asked of the host before there is something to say"


async def test_memory_that_stays_low_is_one_message_with_the_three_largest():
    w = Watch(Store(), facts(5, groups=GROUPS))
    await w.at(0, 128, 5)
    [said] = await w.at(5, 128, 5)

    assert said["target"] == HOST and said["steps"] == [] and "ada" in said["title"]
    reason = str(said["reason"])
    assert reason.index("a.service 30") < reason.index("ipa 8") < reason.index("101 2")
    assert "tiny" not in reason
    [again] = await w.at(9, 128, 4)
    assert again["key"] == said["key"] and w.asked == 1
    # A little more than the level is still the same incident; well above it ends it.
    assert (await w.at(10, 128, 9))[0]["key"] == said["key"]
    assert await w.at(11, 128, 40) == []
    await w.at(12, 128, 5)
    [next_one] = await w.at(17, 128, 5)
    assert next_one["key"] != said["key"]


async def test_almost_nothing_left_is_said_at_once():
    w = Watch(Store(), facts(1))
    [said] = await w.at(0, 128, 1)
    assert said["target"] == HOST


async def test_what_zfs_gives_back_is_not_low():
    w = Watch(Store(), facts(5, arc_gb=20))
    await w.at(0, 128, 5)
    assert await w.at(5, 128, 5) == []
    assert await w.at(6, 128, 5) == [] and w.asked == 1, "not asked again every minute"


async def test_a_host_that_cannot_say_who_holds_it_is_named_all_the_same():
    w = Watch(Store(), None)
    await w.at(0, 128, 5)
    [said] = await w.at(5, 128, 5)
    assert "not recorded" in str(said["reason"])


async def test_what_is_read_too_long_ago_says_nothing():
    store = Store()
    w = Watch(store)
    machine(store, 128, 1, at=utcnow() - timedelta(hours=1))
    await low.watch(store, w.write, w.ask, utcnow())
    assert low.wanted(store) == []


def guest(store: Store, vmid: int, max_gb: int, min_gb: int | None, **more: Any) -> None:
    host_id = more.pop("host_id", HOST)
    g = Guest(
        id=f"pve:home:{vmid}", host_id=host_id, kind=GuestKind.VM, native_id=str(vmid),
        name=f"vm{vmid}", capacity=Resources(memory_mb=max_gb * GB),
        memory_min_mb=None if min_gb is None else min_gb * GB,
        **{"state": GuestState.RUNNING, **more},
    )  # fmt: skip
    store.put("guest", g.id, g)


def test_guests_are_counted_by_what_they_are_held_not_by_their_limit():
    store = Store()
    machine(store, 64, 30)
    guest(store, 1, 48, 16)
    guest(store, 2, 48, 16)
    guest(store, 3, 64, 64, state=GuestState.STOPPED)
    guest(store, 4, 64, 64, template=True)
    guest(store, 5, 64, None)

    assert low.promised(Fleet(store).guests()) == {
        "most_mb": 96 * GB,
        "least_mb": 32 * GB,
        "guests": 2,
    }
    assert low.wanted(store) == [], "more than it has at most is how ballooning works"

    guest(store, 6, 40, 40, state=GuestState.STOPPED, onboot=True)
    [said] = low.wanted(store)
    assert said["key"] == f"memory-promised:{HOST}" and said["steps"] == []
    assert "72" in str(said["reason"]) and "64" in str(said["reason"])


@pytest.mark.parametrize(
    ("kind", "config", "least"),
    [
        (GuestKind.VM, {}, 8192),
        (GuestKind.VM, {"balloon": 2048}, 2048),
        (GuestKind.VM, {"balloon": 0}, 8192),
        (GuestKind.VM, {"balloon": "9999"}, 8192),
        (GuestKind.LXC, {}, 0),
    ],
)
def test_what_a_guest_is_held_at_least(kind, config, least):
    assert proxmox.held_mb(kind, config, 8192) == least


def test_a_proxmox_server_with_an_agent_is_one_machine():
    store = Store()
    machine(store, 64, 30)
    node = "pve:home:node:ada"
    proxmox_side = Host(
        id=node, name="ada", platform=Platform.PROXMOX, address="192.0.2.1", cluster="home",
        capacity=Resources(memory_mb=64 * GB), observed=Observed(source="proxmox-api"),
    )  # fmt: skip
    store.put("host", node, proxmox_side)
    guest(store, 1, 80, 80, host_id=node)

    on_the_page = [g for g in Fleet(store).guests() if g.host_id == HOST]
    assert low.promised(on_the_page) == {"most_mb": 80 * GB, "least_mb": 80 * GB, "guests": 1}
    [said] = low.wanted(store)
    assert said["target"] == HOST


async def test_a_host_that_is_gone_or_silent_has_no_shortage_any_more():
    for gone in (True, False):
        store = Store()
        w = Watch(store, facts(1))
        assert await w.at(0, 128, 1)
        if gone:
            store.delete("host", HOST)
        else:
            machine(store, 128, 1, at=w.start - timedelta(hours=1))
        await low.watch(store, w.write, w.ask, w.start + timedelta(minutes=1))
        assert low.wanted(store) == []
