"""The job that switches the order on: who approves it, what it sends, what it says."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.adapters.runner import CommandError
from opstend.core import jobs
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Step, Untouched
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store as Memory
from opstend.memory_guard import apply, job, rank
from opstend.security import scanner
from opstend.selfmanage.reconciler import Observations, Reconciler


class Store:
    def list(self, _kind: str) -> list[dict[str, Any]]:
        return []


def runner(refused: str = "", sent: list[Any] | None = None, old: bool = False) -> Any:
    async def run(argv: list[str], **kwargs: Any) -> Any:
        if sent is not None:
            sent.append((argv, json.loads(kwargs["input_data"])))
        answer = {"refused": refused} | ({} if old else {"ranker": rank.own_sum()})
        return SimpleNamespace(stdout=json.dumps(answer), code=0)

    return SimpleNamespace(run=run)


def test_switching_it_on_waits_for_a_person_whoever_made_the_job() -> None:
    assert jobs._waits_for_a_person(Step(action=job.ACTION, params={"host": "h", "on": True}))
    assert not jobs._waits_for_a_person(Step(action=job.ACTION, params={"host": "h", "on": False}))


def test_the_host_gets_settings_it_accepts() -> None:
    sent: list[Any] = []
    asyncio.run(job.switch(runner(sent=sent), Store(), True, "pve"))
    ((argv, request),) = sent
    assert argv == job.COMMAND and request["on"] is True
    assert apply.checked(request["config"])


def test_a_refusal_fails_the_job_with_its_reason() -> None:
    with pytest.raises(jobs.JobError, match="already sets what is ended first"):
        asyncio.run(job.switch(runner("order"), Store(), True, "pve"))


def test_a_machine_without_an_order_is_a_finding_and_one_with_a_guard_is_not() -> None:
    bare = {"systemd": True, "ours": False, "writers": [], "earlyoom": {"settings": "-r 3600"}}
    (found,) = scanner.memory_guard_findings("linux:a", bare)
    assert found.action == job.ACTION
    for other in (
        {**bare, "ours": True},
        {**bare, "systemd": False},
        {**bare, "writers": ["/etc/systemd/system/p.service"]},
        {**bare, "earlyoom": {"settings": "-m 5"}},
        {},
    ):
        assert scanner.memory_guard_findings("linux:a", other) == []


def reconciler() -> Reconciler:
    registry = ActionRegistry()

    async def done(params: dict[str, Any], ctx: Any) -> dict[str, Any]:
        return {}

    registry.register(FunctionAction(job.ACTION, "x", describe=lambda p: "order", execute=done))
    return Reconciler(Governor(Policy()), Engine(Memory(), AuditLog(), registry))


async def test_the_order_is_offered_once_per_host_and_a_no_stays_a_no() -> None:
    (finding,) = scanner.memory_guard_findings(
        "linux:entry",
        {"systemd": True, "ours": False, "writers": [], "earlyoom": {"settings": None}},
    )
    r, now = reconciler(), datetime.now(UTC)
    seen = Observations(findings=[finding], hosts=[])

    def offers(at: datetime) -> list[Any]:
        return [p for p in r.propose(seen, at) if p.key.startswith("memory-guard:")]

    (offer,) = offers(now)
    assert offer.ask and offer.steps[0].params["on"] is True
    await r.act(r.propose(seen, now), now)
    await r.act(r.propose(seen, now), now)
    (made,) = [j for j in r.engine.list() if j.idempotency_key.startswith("memory-guard:")]
    assert made.state == jobs.JobState.AWAITING_APPROVAL
    await r.engine.reject(made.id, "admin")
    assert offers(now + timedelta(days=30)) == []
    await r.act(r.propose(seen, now), now)
    r.engine.store.delete("job", made.id)  # thinned out
    assert offers(now + timedelta(days=30)) == []


def fleet(*workloads: dict[str, Any]) -> Memory:
    store = Memory()
    for w in workloads:
        store.put("workload", w["id"], w)
    return store


def cluster(*stores: Memory) -> Any:
    """The replicated write: what is written through it every node then has."""

    async def write(command: dict[str, Any]) -> None:
        assert command["op"] == "put"
        for store in stores:
            store.put(command["kind"], command["id"], command["data"])

    return write


def switched(store: Memory, on: bool) -> dict[str, Any]:
    return dict(job.switched("linux:a", on, job.settings(store) if on else None)["data"])


def test_the_list_is_kept_current_on_the_hosts_that_are_on_and_recorded() -> None:
    store, sent, recorded = fleet(), list[Any](), list[Any]()
    write = cluster(store)

    def record(*args: Any, **kwargs: Any) -> None:
        recorded.append((args, kwargs))

    def keep() -> None:
        asyncio.run(job.keep(store, {"linux:a": runner(sent=sent)}, record, write))

    keep()
    assert sent == []  # nowhere switched on
    store.put(job.SWITCHED, "linux:a", switched(store, True))
    keep()
    assert sent == []  # nothing changed
    store.put("workload", "try", {"id": "try", "environment": "sandbox", "services": []})
    keep()
    ((argv, request),) = sent
    assert argv == job.COMMAND
    # A version that does not know "classes" must refuse this, not read it as "off".
    assert request["on"] is True and request["config"] is None and request["classes"]
    ((args, kwargs),) = recorded
    assert args[:3] == ("opstend", "host.memory_guard.classes", "linux:a")
    assert "wl-try" in kwargs["detail"]["changed"]
    keep()
    assert len(sent) == 1  # once


def test_a_node_that_is_behind_is_asked_again_for_the_ranker_and_recorded_once() -> None:
    store, sent, recorded = fleet(), list[Any](), list[Any]()
    write = cluster(store)
    # Switched on by an earlier version of OpsTend.
    store.put(job.SWITCHED, "linux:a", {**switched(store, True), "ranker": "earlier"})
    store.put("workload", "try", {"id": "try", "environment": "sandbox", "services": []})

    def keep(old: bool) -> None:
        hosts = {"linux:a": runner(sent=sent, old=old)}
        asyncio.run(job.keep(store, hosts, lambda *a, **k: recorded.append(a), write))

    keep(True)
    keep(True)
    assert (len(sent), len(recorded)) == (2, 1)
    keep(False)  # updated meanwhile
    keep(False)
    assert (len(sent), len(recorded)) == (3, 1)


def test_after_a_change_of_leader_the_new_one_goes_on() -> None:
    old, new = fleet(), fleet()
    write, sent = cluster(old, new), list[Any]()
    asyncio.run(write({"op": "put", "kind": job.SWITCHED, "id": "linux:a",
                       "data": switched(old, True)}))  # fmt: skip
    app = {"id": "try", "environment": "sandbox", "services": []}
    new.put("workload", "try", app)
    hosts = {"linux:a": runner(sent=sent)}
    asyncio.run(job.keep(new, hosts, lambda *a, **k: None, write))
    assert len(sent) == 1
    # What it did, the leader after it knows.
    old.put("workload", "try", app)
    asyncio.run(job.keep(old, hosts, lambda *a, **k: None, write))
    assert len(sent) == 1
    asyncio.run(write({"op": "put", "kind": job.SWITCHED, "id": "linux:a",
                       "data": switched(old, False)}))  # fmt: skip
    old.delete("workload", "try")
    asyncio.run(job.keep(old, hosts, lambda *a, **k: None, write))
    assert len(sent) == 1  # off stays off


def test_a_host_whose_settings_are_gone_is_noted_as_off_once() -> None:
    store, sent, recorded = fleet(), list[Any](), list[Any]()
    store.put(job.SWITCHED, "linux:a", switched(store, True))
    store.put("workload", "try", {"id": "try", "environment": "sandbox", "services": []})
    hosts = {"linux:a": runner("off", sent)}

    def record(*args: Any, **kwargs: Any) -> None:
        recorded.append(args)

    for _ in range(2):
        asyncio.run(job.keep(store, hosts, record, cluster(store)))
    assert len(sent) == 1 and store.get(job.SWITCHED, "linux:a")["on"] is False
    assert recorded == [("opstend", "host.memory_guard.gone", "linux:a")]


def test_the_early_guard_is_asked_in_a_way_an_earlier_version_refuses() -> None:
    sent: list[Any] = []

    async def run(argv: list[str], **kwargs: Any) -> Any:
        sent.append(json.loads(kwargs["input_data"]))
        return SimpleNamespace(stdout=json.dumps({"refused": "", "soft_mb": 6000}), code=0)

    found = asyncio.run(job.early_guard(SimpleNamespace(run=run), True, "pve", [6144, 2048]))
    assert sent == [{"on": True, "config": None, "early": True, "levels": [6144, 2048]}]
    assert found == {"soft_mb": 6000}


def test_the_early_guard_is_offered_after_the_order_and_a_no_stays() -> None:
    there = {"systemd": True, "ours": True, "writers": [], "earlyoom": {"settings": None},
             "early": False, "about": {"soft": 6, "hard": 2, "soft_mb": 6144, "hard_mb": 2048}}  # fmt: skip
    (found,) = scanner.memory_guard_findings("linux:a", there)
    assert found.params == {"early": "yes", "soft_mb": "6144", "hard_mb": "2048"}
    assert scanner.memory_guard_findings("linux:a", {**there, "early": True}) == []
    r, now = reconciler(), datetime.now(UTC)
    seen = Observations(findings=[found], hosts=[])
    (offer,) = [p for p in r.propose(seen, now) if p.key.startswith("memory-early:")]
    assert offer.ask and offer.steps[0].params["early"] is True
    assert offer.steps[0].params["soft_mb"] == 6144


@pytest.mark.parametrize(
    "exc,untouched",
    [
        (CommandError(["memory-guard-apply"], 2, "invalid request: config"), True),
        (PermissionError("not allowed"), True),
        (CommandError(["memory-guard-apply"], -1, "timed out"), False),
        (RuntimeError("connection lost"), False),
    ],
)
def test_only_a_real_refusal_of_an_older_version_says_nothing_was_changed(
    exc: Exception, untouched: bool
) -> None:
    async def run(*_: object, **__: object) -> SimpleNamespace:
        raise exc

    with pytest.raises(jobs.JobError) as raised:
        asyncio.run(job.early_guard(SimpleNamespace(run=run), True, "pve", [6144, 2048]))
    assert isinstance(raised.value, Untouched) is untouched
    assert ("not known" in str(raised.value)) is not untouched


@pytest.mark.parametrize("state", [jobs.JobState.FAILED, jobs.JobState.REJECTED])
def test_an_early_guard_that_did_not_work_is_not_offered_again(state: jobs.JobState) -> None:
    there = {"systemd": True, "ours": True, "writers": [], "earlyoom": {"settings": None},
             "early": False, "about": {"soft_mb": 6144, "hard_mb": 2048}}  # fmt: skip
    (found,) = scanner.memory_guard_findings("linux:a", there)
    r, now = reconciler(), datetime.now(UTC)
    seen = Observations(findings=[found], hosts=[])
    (offer,) = [p for p in r.propose(seen, now) if p.key.startswith("memory-early:")]
    made = SimpleNamespace(
        idempotency_key=offer.key, state=state, updated_at=now - timedelta(days=30)
    )
    r.engine.list = lambda *_, **__: [made]  # type: ignore[method-assign]
    assert [p for p in r.propose(seen, now) if p.key.startswith("memory-early:")] == []


def test_no_finding_where_another_guard_or_an_own_setup_acts() -> None:
    there = {"systemd": True, "ours": True, "writers": [], "earlyoom": {"settings": None},
             "early": False, "about": {"soft_mb": 6144, "hard_mb": 2048}}  # fmt: skip
    assert scanner.memory_guard_findings("linux:a", {**there, "other": ["systemd-oomd"]}) == []
    own = {"settings": None, "own": "/etc/systemd/system/earlyoom.service"}
    assert scanner.memory_guard_findings("linux:a", {**there, "earlyoom": own}) == []


def test_following_the_classes_keeps_what_is_known_of_the_early_guard() -> None:
    store = fleet()
    levels = {"soft_mb": 6000}
    store.put(job.SWITCHED, "linux:a", {**switched(store, True), "early": levels})
    store.put("workload", "try", {"id": "try", "environment": "sandbox", "services": []})
    asyncio.run(job.keep(store, {"linux:a": runner()}, lambda *a, **k: None, cluster(store)))
    assert store.get(job.SWITCHED, "linux:a")["early"] == levels


@pytest.mark.parametrize("reason", ["off", "guard", "earlyoom", "changed", "busy"])
def test_a_refusal_before_the_first_write_says_nothing_was_changed(reason: str) -> None:
    async def run(*_: object, **__: object) -> SimpleNamespace:
        return SimpleNamespace(stdout=json.dumps({"refused": reason}))

    with pytest.raises(Untouched):
        asyncio.run(job.early_guard(SimpleNamespace(run=run), True, "pve", [6144, 2048]))
