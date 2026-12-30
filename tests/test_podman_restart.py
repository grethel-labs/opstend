"""Podman does not start a crashed container with user IDs of its own again
(containers/podman#29925): the agent does (`workloads.backends.podman_restart`)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from opstend.workloads.backends import crashed as rules
from opstend.workloads.backends import podman_restart

ID = "a" * 64
NAME = "shop-web"


class Podman:
    """One container, as far as the watcher asks."""

    def __init__(self) -> None:
        self.id, self.status, self.policy, self.exit = ID, "exited", "always", 137
        self.starts: list[list[str]] = []
        self.fails = 0
        self.gate: asyncio.Event | None = None
        self.apps: str | None = ID + "\n"  # None: Podman is not there

    async def run(self, argv: list[str]) -> SimpleNamespace:
        if argv[:2] == ["podman", "ps"]:
            if self.apps is None:
                raise FileNotFoundError("podman")
            return SimpleNamespace(code=0, stdout=self.apps, stderr="")
        if argv[:2] == ["podman", "inspect"]:
            if argv[-1] != self.id:
                return SimpleNamespace(code=125, stdout="", stderr="no such container")
            line = f"{self.id}\t{self.status}\t{self.policy}\t{self.exit}\n"
            return SimpleNamespace(code=0, stdout=line, stderr="")
        assert argv[:2] == ["podman", "start"]
        if self.gate:
            await self.gate.wait()
        self.starts.append(argv)
        if self.fails:
            self.fails -= 1
            return SimpleNamespace(code=125, stdout="", stderr="cannot")
        self.status = "running"
        return SimpleNamespace(code=0, stdout="", stderr="")


class Clock:
    """Time that only passes when somebody sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def make(podman: Podman, clock: Clock, copying: bool = False) -> podman_restart.Restarts:
    async def writes(name: str) -> bool:
        return copying

    return podman_restart.Restarts(podman.run, writes, now=lambda: clock.now, sleep=clock.sleep)


def event(status: str, ident: str = ID, name: str = NAME, label: str = "opstend.workload") -> str:
    said = {"ID": ident, "Name": name, "Status": status, "Type": "container"}
    return json.dumps(said | {"Attributes": {label: "shop"}})


async def settle() -> None:
    for _ in range(30):
        await asyncio.sleep(0)


async def crash(restarts, podman, **kw) -> None:
    podman.status = "exited"
    restarts.happened(event("restart", **kw))
    await settle()


async def test_a_crashed_container_is_started_again_by_its_id():
    podman, clock = Podman(), Clock()
    await crash(make(podman, clock), podman)
    assert podman.starts == [["podman", "start", ID]]
    assert clock.slept == [1]


async def test_nothing_is_done_where_podman_starts_it_itself():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    restarts.happened(event("restart"))
    restarts.happened(event("start"))
    await settle()
    assert podman.starts == []


async def test_only_a_container_that_is_still_as_it_crashed_is_started():
    for change in ("running", "gone", "policy", "created"):
        podman, clock = Podman(), Clock()
        restarts = make(podman, clock)
        restarts.happened(event("restart"))
        if change == "gone":
            podman.id = "b" * 64  # removed, or made again
        elif change == "policy":
            podman.policy = "no"
        else:
            podman.status = change
        await settle()
        assert podman.starts == [], change


async def test_what_opstend_stops_or_removes_stays_down_until_it_is_started():
    for command in (
        ["podman", "stop", "--time", "10", NAME],
        ["podman", "kill", ID[:12]],
        ["podman", "rm", "-f", "--depend", NAME],
        ["podman", "container", "stop", NAME],
        ["podman", "stop", "--all"],
    ):
        podman, clock = Podman(), Clock()
        restarts = make(podman, clock)
        restarts.happened(event("restart"))
        await restarts.saw(command)
        await settle()
        assert podman.starts == [], command
        # A crash reported late, of before that command, is left alone as well.
        await crash(restarts, podman)
        assert podman.starts == [], command
        await restarts.saw(["podman", "start", NAME])
        await crash(restarts, podman)
        assert len(podman.starts) == 1, command


async def test_a_start_by_opstend_takes_the_place_of_ours():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    restarts.happened(event("restart"))
    await restarts.saw(["podman", "restart", NAME])
    await settle()
    assert podman.starts == []


async def test_a_command_that_stops_waits_for_a_start_under_way():
    """Else the stop finds it exited, does nothing, and it runs during the copy."""
    podman, clock = Podman(), Clock()
    podman.gate = asyncio.Event()
    restarts = make(podman, clock)
    await crash(restarts, podman)
    stopping = asyncio.create_task(restarts.saw(["podman", "stop", NAME]))
    await settle()
    assert not stopping.done()
    podman.gate.set()
    await stopping
    assert len(podman.starts) == 1


async def test_data_a_copy_writes_into_is_not_started_on():
    podman, clock = Podman(), Clock()
    await crash(make(podman, clock, copying=True), podman)
    assert podman.starts == []


async def test_a_crash_loop_waits_longer_each_time_and_begins_anew_once_stable():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    for _ in range(9):
        await crash(restarts, podman)
    assert clock.slept == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    clock.now += rules.STABLE
    await crash(restarts, podman)
    assert clock.slept[-1] == 1


async def test_a_start_that_fails_is_tried_again_but_not_for_ever():
    podman, clock = Podman(), Clock()
    podman.fails = 100
    await crash(make(podman, clock), podman)
    assert len(podman.starts) == rules.TRIES


STATES = ["podman", "inspect", "--format", "{{.Name}}\t" + podman_restart.COLUMN, NAME]


async def test_the_state_query_says_what_was_started_again():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    asked = f"{NAME}\t{podman_restart.COLUMN}\nother\t{podman_restart.COLUMN}\n"
    assert restarts.answer(STATES, asked) == f"{NAME}\t\nother\t\n"
    await crash(restarts, podman)
    first = restarts.answer(STATES, asked).splitlines()[0].split("\t")[1]
    assert first.split(",") == ["1", "137", first.split(",")[2], "0"]
    await crash(restarts, podman)
    second = restarts.answer(STATES, asked).splitlines()[0].split("\t")[1].split(",")
    assert second[0] == "2" and second[3] == "1"  # it keeps crashing
    clock.now += rules.STABLE
    third = restarts.answer(STATES, asked).splitlines()[0].split("\t")[1].split(",")
    assert third[0] == "2" and third[3] == "0"


async def test_an_answer_of_another_command_is_left_as_it_is():
    restarts = make(Podman(), Clock())
    assert restarts.answer(["cat", "x"], podman_restart.COLUMN) == podman_restart.COLUMN


async def test_a_container_opstend_did_not_make_is_left_alone():
    podman, clock = Podman(), Clock()
    make(podman, clock).happened(event("restart", label="somebody.else"))
    await settle()
    assert podman.starts == []


async def test_what_is_no_event_is_left_alone():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    for line in ("", "not json", "[1]", event("restart", ident="--all"), event("died")):
        restarts.happened(line)
    await settle()
    assert podman.starts == []


async def test_a_start_seen_after_the_stop_releases():
    """Somebody else started it, not through the agent: its next crash counts again."""
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    await restarts.saw(["podman", "stop", NAME])
    later = json.loads(event("start")) | {"timeNano": 4_000_000_000 * 10**9}
    restarts.happened(json.dumps(later))
    await crash(restarts, podman)
    assert len(podman.starts) == 1


async def test_podmans_events_are_followed_only_once_there_are_applications():
    """A process that waits costs memory, and most computers have no container."""
    for nothing in (None, ""):
        podman, clock = Podman(), Clock()
        podman.apps = nothing
        restarts = make(podman, clock)
        waiting = asyncio.create_task(restarts.applications())
        await settle()
        restarts.answer(["podman", "ps", "-a"], "")  # a look makes no container
        await settle()
        assert not waiting.done()
        podman.apps = ID + "\n"
        restarts.answer(["podman", "create", "--name", NAME, "image"], ID)
        await settle()
        assert waiting.done()


async def test_the_events_are_left_once_the_last_container_is_gone():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    waiting = asyncio.create_task(restarts.none_left())
    restarts.answer(["podman", "rm", "-f", "other"], "")  # one is still there
    await settle()
    assert not waiting.done()
    podman.apps = ""
    restarts.answer(["podman", "rm", "-f", NAME], "")
    await settle()
    assert waiting.done()


# As Podman 4.9.3 writes them (Ubuntu 24.04): the time as text, no `timeNano`.
PODMAN_4 = (
    '{"ID":"' + ID + '","Image":"docker.io/library/alpine:3.22","Name":"shop-web",'
    '"Status":"start","Time":"2026-12-30T05:24:02.748357945Z","Type":"container",'
    '"Attributes":{"opstend.workload":"shop"}}'
)
THEN = 1798608242.748357  # the same moment


async def test_a_start_by_hand_releases_the_hold_whatever_podman_calls_the_time():
    for said in (
        PODMAN_4,
        event("start")[:-1] + f', "time": {int(THEN)}, "timeNano": {int(THEN * 1e9)}}}',
        event("start")[:-1] + f', "time": {int(THEN)}}}',
        event("start"),  # no time at all: when it arrived
    ):
        podman, clock = Podman(), Clock()
        restarts = make(podman, clock)
        restarts.rules.wall = lambda: THEN - 60
        await restarts.saw(["podman", "stop", NAME])
        restarts.rules.wall = lambda: THEN
        restarts.wall = lambda: THEN
        restarts.happened(said)  # a person starts it on the machine
        await crash(restarts, podman)
        assert len(podman.starts) == 1, said


async def test_a_start_from_before_the_stop_releases_nothing():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    restarts.rules.wall = lambda: THEN + 60
    await restarts.saw(["podman", "stop", NAME])
    restarts.happened(PODMAN_4)
    await crash(restarts, podman)
    assert podman.starts == []


async def test_nothing_is_kept_of_a_removed_container():
    podman, clock = Podman(), Clock()
    restarts = make(podman, clock)
    await crash(restarts, podman)
    assert restarts.rules.said(NAME)
    await restarts.saw(["podman", "rm", "-f", NAME])
    restarts.answer(["podman", "rm", "-f", NAME], "")
    assert not (restarts.rules._names or restarts.rules._done or restarts.rules._held)
