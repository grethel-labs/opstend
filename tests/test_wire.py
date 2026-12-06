"""What the leader writes reaches every other node as it was written.

Seen in the lab: one write held a translated text, the leader could not send it, and from
then on no change reached any follower until one of them called an election. Here real
writers go through the real transport; `followed` checks that every node reads the same.
"""

from opstend.cluster import retire
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.models import Node
from opstend.core.store import Store
from opstend.i18n import localize, tr, translate
from wired import followed


async def test_a_job_with_translated_texts_reads_the_same_on_every_node():
    store = Store(":memory:")

    async def write(change):
        return store.apply(followed(change))

    async def fails(params, ctx):
        raise RuntimeError(tr("The cluster did not answer in time."))

    registry = ActionRegistry()
    registry.register(FunctionAction("a", "power", describe=lambda p: tr("Answer questions"),
                                     execute=fails))  # fmt: skip
    engine = Engine(store, AuditLog(), registry, writer=write)
    job = await engine.preview(
        Job(title=tr("Answer questions"), category="power", target="g",
            steps=[Step(action="a")]),
        auto_approve=True,
    )  # fmt: skip
    done = await engine.run(job.id)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    stored = localize(store.get("job", job.id), "de")
    assert stored["title"] == translate("Answer questions", "de") != "Answer questions"
    error = "The cluster did not answer in time."
    assert stored["steps"][0]["error"] == translate(error, "de") != error


async def test_an_applications_checks_and_messages_read_the_same_on_every_node(monkeypatch):
    from opstend.adapters.runner import Result, Runner
    from opstend.workloads import manager
    from opstend.workloads.catalog import load_builtin

    class Answers(Runner):
        async def run(self, argv, **kw):
            return Result(argv, 0, "\n200", "")

    async def now(*_a):
        return None

    monkeypatch.setattr(manager.asyncio, "sleep", now)
    w = load_builtin()["jellyfin"].instantiate("jf", "Jellyfin", {}, {})
    w.tests = await manager.smoke_tests(w, Answers())
    assert any(t["service"] == "egress" for t in w.tests), "its outbound proxy is checked"
    store = Store(":memory:")
    doc = {**w.model_dump(mode="json"), "tests": w.tests}
    store.apply(followed({"op": "put", "kind": "workload", "id": w.id, "data": doc}))
    there = localize(store.get("workload", w.id), "de")
    assert "The outbound proxy answers" not in str(there["tests"])

    for name in ("a", "c"):
        store.put("node", name, Node(id=name, name=name, address="x", host_id=f"linux:{name}"))
    store.put("workload", "w", {"id": "w", "name": "Wiki", "host_id": "linux:c",
                                "state": "running"})  # fmt: skip
    store.set_meta("peers", '{"a": "u", "c": "v"}')

    async def write(change):
        return store.apply(followed(change))

    await retire.forget(store, write, "c")
    assert store.get("workload", "w")["i18n"]["message"]["t"].startswith("Its machine")


async def test_a_change_that_cannot_be_sent_is_refused_and_the_job_says_where():
    import asyncio
    from datetime import UTC, datetime

    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    task = asyncio.create_task(rt.raft.run())
    try:
        for _ in range(100):
            if rt.raft.role == "leader":
                break
            await asyncio.sleep(0.05)
        last = rt.raft.last_index

        async def writes(params, ctx):
            data = {"id": "x", "seen": datetime.now(UTC)}
            await rt.write({"op": "put", "kind": "note", "id": "x", "data": data})
            return {}

        registry = ActionRegistry()
        registry.register(FunctionAction("w", "power", describe=lambda p: "w", execute=writes))
        engine = Engine(rt.store, AuditLog(), registry)
        job = await engine.preview(
            Job(title="t", category="power", target="g", steps=[Step(action="w")]),
            auto_approve=True,
        )
        done = await engine.run(job.id)
        assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
        assert "data.seen" in done.steps[0].error and "datetime" in done.steps[0].error
        assert rt.raft.last_index == last, "nothing entered the log"
        assert rt.store.get("note", "x") is None
        assert localize(rt.store.get("job", job.id), "de")["steps"][0]["error"] != str(
            done.steps[0].error
        )
    finally:
        task.cancel()
