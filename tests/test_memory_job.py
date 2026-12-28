"""The job that switches the order on: who approves it, what it sends, what it says."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from opstend.core import jobs
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Step
from opstend.core.policy import Governor, Policy
from opstend.core.store import Store as Memory
from opstend.memory_guard import apply, job
from opstend.security import scanner
from opstend.selfmanage.reconciler import Observations, Reconciler


class Store:
    def list(self, _kind: str) -> list[dict[str, Any]]:
        return []


def runner(refused: str = "", sent: list[Any] | None = None) -> Any:
    async def run(argv: list[str], **kwargs: Any) -> Any:
        if sent is not None:
            sent.append((argv, json.loads(kwargs["input_data"])))
        return SimpleNamespace(stdout=json.dumps({"refused": refused}), code=0)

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


def test_the_list_is_kept_current_on_the_hosts_that_are_on_and_recorded() -> None:
    store, sent, recorded = fleet(), list[Any](), list[Any]()

    def record(*args: Any, **kwargs: Any) -> None:
        recorded.append((args, kwargs))

    on = runner(sent=sent)
    asyncio.run(job.keep(store, {"linux:a": on}, record))
    assert sent == []  # nowhere switched on
    store.put(job.SWITCHED, "linux:a", {"id": "linux:a", "on": True, "config": job.settings(store)})
    asyncio.run(job.keep(store, {"linux:a": on}, record))
    assert sent == []  # nothing changed
    store.put("workload", "try", {"id": "try", "environment": "sandbox", "services": []})
    asyncio.run(job.keep(store, {"linux:a": on}, record))
    ((argv, request),) = sent
    assert argv == job.COMMAND and list(request) == ["classes"]
    ((args, kwargs),) = recorded
    assert args[:3] == ("opstend", "host.memory_guard.classes", "linux:a")
    assert "wl-try" in kwargs["detail"]["changed"]
    asyncio.run(job.keep(store, {"linux:a": on}, record))
    assert len(sent) == 1  # once
