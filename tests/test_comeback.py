"""An application a job took down comes back, or stays as it was (#953)."""

from __future__ import annotations

from typing import Any

import pytest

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
        "new_images": NEW,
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
        ({"phase": Phase.STARTED, "new_images": OLD}, Action.START_OLD),
        ({"phase": Phase.STARTED, "has_data": False}, Action.START_OLD),
        # Other images, data, and no backup: a person decides.
        ({"phase": Phase.STARTED}, Action.ASK),
        # A backup was half written back: nothing starts by itself.
        ({"phase": Phase.WRITING, "backup": "b1"}, Action.ASK),
        ({"phase": Phase.WRITING, "new_images": OLD}, Action.ASK),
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
        self.quiet = True
        self.fails = False

    async def write(self, op: dict[str, Any]) -> None:
        if op["op"] == "put":
            self.store.put(op["kind"], op["id"], op["data"])
        else:
            self.store.delete(op["kind"], op["id"])

    async def prove_quiet(self, m: Mark) -> bool:
        return self.quiet

    async def act(self, action: Action, m: Mark) -> None:
        if self.fails:
            raise RuntimeError("the registry is away")
        self.done.append((action, m.was_running))

    async def tell(self, m: Mark, why: str) -> None:
        self.told.append(why)

    async def settle(self, busy: set[str] | None = None) -> None:
        await comeback.settle(
            self.store, self.write, busy or set(), self.prove_quiet, self.act, self.tell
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
        fleet.store, fleet.write, set(), removed_meanwhile, fleet.act, fleet.tell
    )
    assert fleet.done == []


async def test_the_phase_moves_on_and_the_mark_goes() -> None:
    fleet = Fleet()
    await marked(fleet)
    await comeback.advance(fleet.write, fleet.store, "app", Phase.STARTED)
    assert fleet.left()[0]["phase"] == "started"
    await comeback.clear(fleet.write, "app")
    assert fleet.left() == []
