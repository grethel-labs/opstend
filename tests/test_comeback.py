"""An application a job took down comes back, or stays as it was (#953)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from opstend.core import inflight
from opstend.core.store import Store
from opstend.workloads import comeback
from opstend.workloads.comeback import Action, Mark, Phase

OLD = {"web": "example.org/web:1"}
NEW = {"web": "example.org/web:2"}


def doc(state: str = "updating", host: str = "h1", image: str = OLD["web"]) -> dict[str, Any]:
    return {
        "id": "app",
        "state": state,
        "host_id": host,
        "services": [{"name": "web", "image": image}],
    }


def mark(**changes: Any) -> Mark:
    given: dict[str, Any] = {
        "id": "app",
        "key": "k" * 32,
        "host_id": "h1",
        "before": doc("running"),
        "after": doc(image=NEW["web"]),
        "was_running": True,
    }
    return Mark.model_validate(given | changes)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        # Nothing of the new version has run: the data is as it was.
        ({"phase": Phase.DOWN}, Action.START_OLD),
        ({"phase": Phase.DOWN, "backup": "b1"}, Action.START_OLD),
        # The new version ran against the data: the way back of the job itself.
        ({"phase": Phase.STARTED, "backup": "b1"}, Action.RESTORE_BACKUP),
        ({"phase": Phase.STARTED, "after": doc()}, Action.START_OLD),
        ({"phase": Phase.STARTED, "has_data": False}, Action.START_OLD),
        # Other images, data, and no backup: a person decides.
        ({"phase": Phase.STARTED}, Action.ASK),
        # A backup was half written back: nothing starts by itself.
        ({"phase": Phase.WRITING, "backup": "b1"}, Action.ASK),
        ({"phase": Phase.WRITING, "after": doc()}, Action.ASK),
    ],
)
def test_what_is_done_follows_what_happened_to_the_data(
    changes: dict[str, Any], expected: Action
) -> None:
    assert comeback.decide(mark(**changes), doc()) == expected


@pytest.mark.parametrize(
    "current",
    [
        None,
        doc("removed"),
        doc("running"),
        doc("stopped"),
        doc("moving"),
        doc("updating", host="h2"),
    ],
)
def test_what_somebody_did_since_is_not_overwritten(current: dict[str, Any] | None) -> None:
    assert comeback.decide(mark(phase=Phase.DOWN), current) == Action.DROP


class Fleet:
    """The store, its writes, and what was done to applications."""

    def __init__(self, state: str = "updating") -> None:
        self.store = Store()
        self.store.put("workload", "app", doc(state))
        self.done: list[tuple[Action, bool]] = []
        self.told: list[str] = []
        self.quiet: bool | None = True
        self.fails = False
        self.held: set[str] = set()

    async def write(self, op: dict[str, Any]) -> None:
        if op["op"] == "put":
            self.store.put(op["kind"], op["id"], op["data"])
        else:
            self.store.delete(op["kind"], op["id"])

    async def prove_quiet(self, m: Mark) -> bool | None:
        return self.quiet

    async def act(self, action: Action, m: Mark) -> None:
        if self.fails:
            raise RuntimeError("the registry is away")
        self.done.append((action, m.was_running))

    async def tell(self, m: Mark, why: str) -> None:
        self.told.append(why)

    async def settle(self, busy: set[str] | None = None) -> None:
        await comeback.settle(
            self.store,
            self.write,
            lambda: busy or set(),
            self.held,
            self.prove_quiet,
            self.act,
            self.tell,
        )

    def left(self) -> list[dict[str, Any]]:
        return self.store.list(comeback.KIND)


async def marked(fleet: Fleet, **changes: Any) -> None:
    await comeback.put(fleet.write, mark(**{"phase": Phase.DOWN} | changes))


async def test_a_left_mark_brings_the_old_state_back_once() -> None:
    fleet = Fleet()
    await marked(fleet)
    await fleet.settle()
    await fleet.settle()
    assert fleet.done == [(Action.START_OLD, True)]
    assert fleet.left() == []


async def test_what_was_stopped_is_brought_back_stopped() -> None:
    fleet = Fleet()
    await marked(fleet, was_running=False)
    await fleet.settle()
    assert fleet.done == [(Action.START_OLD, False)]


async def test_a_job_at_work_keeps_its_application() -> None:
    fleet = Fleet()
    await marked(fleet)
    await fleet.settle({"workload/app"})
    assert fleet.done == []
    assert len(fleet.left()) == 1


async def test_nothing_is_done_while_a_command_may_still_run() -> None:
    fleet = Fleet()
    fleet.quiet = False
    await marked(fleet)
    await fleet.settle()
    assert fleet.done == []
    assert fleet.told == ["waiting"]
    assert len(fleet.left()) == 1


async def test_a_way_back_that_fails_is_said_and_left_to_a_person() -> None:
    fleet = Fleet()
    fleet.fails = True
    await marked(fleet)
    await fleet.settle()
    assert fleet.told == ["failed"]
    fleet.fails = False
    await fleet.settle()  # not tried again by itself: a person presses the button
    assert fleet.done == []
    assert fleet.left()[0]["asks"] is True


async def test_what_cannot_be_decided_is_left_to_a_person() -> None:
    fleet = Fleet()
    await marked(fleet, phase=Phase.WRITING)
    await fleet.settle()
    await fleet.settle()
    assert fleet.done == []
    assert fleet.told == ["ask"]


async def test_a_mark_about_something_past_is_dropped() -> None:
    fleet = Fleet("removed")
    await marked(fleet)
    await fleet.settle()
    assert fleet.done == []
    assert fleet.left() == []


async def test_a_change_made_while_the_machine_was_asked_is_respected() -> None:
    fleet = Fleet()
    await marked(fleet)

    async def removed_meanwhile(m: Mark) -> bool:
        fleet.store.put("workload", "app", doc("removed"))
        return True

    await comeback.settle(
        fleet.store, fleet.write, set, set(), removed_meanwhile, fleet.act, fleet.tell
    )
    assert fleet.done == []


async def test_the_phase_moves_on_and_the_mark_goes() -> None:
    fleet = Fleet()
    await marked(fleet)
    await comeback.advance(fleet.write, fleet.store, "app", Phase.STARTED)
    assert fleet.left()[0]["phase"] == "started"
    await comeback.clear(fleet.write, "app")
    assert fleet.left() == []


async def test_where_nothing_can_be_shown_a_person_decides() -> None:
    fleet = Fleet()
    fleet.quiet = None
    await marked(fleet)
    await fleet.settle()
    assert fleet.done == []
    assert fleet.told == ["unproven"]


async def test_the_way_back_runs_under_a_key_of_its_own() -> None:
    fleet = Fleet()
    await marked(fleet)
    keys: list[tuple[str, str]] = []

    async def act(action: Action, m: Mark) -> None:
        keys.append((inflight.key(), fleet.left()[0]["key"]))

    await comeback.settle(fleet.store, fleet.write, set, set(), fleet.prove_quiet, act, fleet.tell)
    [(used, noted)] = keys
    assert used == noted and used != "k" * 32


class Images:
    def __init__(self, *present: str, free: list[int] | None = None) -> None:
        self.present = present
        self.free = free or []
        self.removed: list[str] = []

    async def run(self, argv: list[str], **kw: Any) -> Any:
        if argv[1] == "info":
            free = self.free.pop(0) if self.free else 100 * 1024**3
            return SimpleNamespace(code=0, stdout=f"{free} 0")
        if argv[1:3] == ["image", "rm"]:
            self.removed.append(argv[-1])
        return SimpleNamespace(code=0 if argv[-1] in self.present else 1, stdout="")


def step(*argv: str) -> Any:
    return SimpleNamespace(argv=list(argv))


@pytest.mark.parametrize(("missing", "pulled"), [(False, ["a", "b"]), (True, ["b"])])
async def test_downloads_come_first_and_only_what_is_missing_on_the_way_back(
    missing: bool, pulled: list[str]
) -> None:
    plan = [step("podman", "pull", "--quiet", x) for x in ("a", "b")] + [step("podman", "run")]
    ran: list[str] = []

    async def run(commands: list[Any]) -> None:
        ran.extend(c.argv[-1] for c in commands)

    rest = await comeback.fetch(plan, Images("a"), run, missing=missing)
    assert ran == pulled
    assert [c.argv[1] for c in rest] == ["run"]


async def test_what_is_being_brought_back_is_held_against_new_jobs() -> None:
    fleet = Fleet()
    await marked(fleet)
    seen: list[set[str]] = []

    async def act(action: Action, m: Mark) -> None:
        seen.append(set(fleet.held))

    await comeback.settle(
        fleet.store, fleet.write, set, fleet.held, fleet.prove_quiet, act, fleet.tell
    )
    assert seen == [{"workload/app"}]
    assert fleet.held == set()


async def test_a_job_that_started_while_the_machine_was_asked_goes_first() -> None:
    fleet = Fleet()
    await marked(fleet)
    running: set[str] = set()

    async def a_job_starts(m: Mark) -> bool:
        running.add("workload/app")
        return True

    await comeback.settle(
        fleet.store, fleet.write, lambda: running, fleet.held, a_job_starts, fleet.act, fleet.tell
    )
    assert fleet.done == []
    assert len(fleet.left()) == 1


async def test_a_download_that_fills_the_disk_is_taken_back() -> None:
    plan = [step("podman", "pull", "--quiet", x) for x in ("a", "b")]
    host = Images("a", free=[10 * 1024**3, 10 * 1024**3, 10 * 1024**3, 1024])

    async def run(commands: list[Any]) -> None:
        pass

    with pytest.raises(RuntimeError, match="left as it is"):
        await comeback.fetch(plan, host, run, missing=False)
    assert host.removed == ["b"], "what was there before stays"


@pytest.mark.parametrize(
    "phase,action",
    [(comeback.Phase.DOWN, "move-back"), (comeback.Phase.STARTED, "move-finish")],
)
def test_a_move_goes_back_until_the_target_has_proven_itself(phase, action):
    mark = comeback.Mark(
        id="a", host_id="linux:a", other="linux:b", before={}, after={}, phase=phase,
        was_running=True,
    )  # fmt: skip
    assert comeback.decide(mark, {"state": "moving", "host_id": "linux:a"}) == action
