"""A trial copy of an application keeps its secrets across a change of leader (#294).

Seen on a cluster: right after `job.adopt` a trial of the vulnerability data service
failed with `no secret with name or id "opstend-upd-advisories-advisories_initial_key"`.
The copy's name was the same for every try, so the node that had lost the lead removed
"its" copy while the next try ran under that name; and a copy tidied away by the new
leader has no secrets left for Podman to read at its start.
"""

import asyncio
import re

import pytest

from opstend.adapters.runner import Result
from opstend.core.audit import AuditLog
from opstend.core.jobs import (
    ActionRegistry,
    Engine,
    FunctionAction,
    Job,
    JobState,
    Step,
    StepState,
)
from opstend.core.store import Store
from opstend.workloads import backups
from test_app_updates import Updating
from test_rehearsal import allowlisted, updating

SECRET = "notes-api-key-1234"


class Forgetful(Updating):
    """A host that keeps Podman's secrets, and loses them once at the copy's first start
    (the new leader's tidying), or refuses to store them again."""

    def __init__(self, log, name, *, lose=True, refuse=False):
        super().__init__(log, name)
        self.secrets: set[str] = set()
        self.expected: set[str] = set()
        self.lose, self.refuse = lose, refuse
        self.lost = False

    async def run(self, argv, **kw):
        if argv[:3] == ["podman", "secret", "create"]:
            if self.lost and self.refuse:
                return Result(argv, 125, "", "secret store locked")
            self.secrets.add(argv[3])
            self.expected.add(argv[3])
        if argv[:3] == ["podman", "secret", "rm"]:
            self.secrets.discard(argv[3])
        if argv[:3] == ["podman", "secret", "inspect"]:
            return Result(argv, 0 if argv[-1] in self.secrets else 1, "", "")
        if argv[:2] == ["podman", "start"] and "upd-" in argv[2] and not self.lost and self.lose:
            self.lost = True
            self.secrets.clear()  # tidied away by the new leader just before the start
        if argv[:2] == ["podman", "start"] and "upd-" in argv[2]:
            missing = sorted(self.expected - self.secrets)
            if missing:
                said = f'Error: no secret with name or id "{missing[0]}"'
                if kw.get("check", True):
                    raise RuntimeError(f"{' '.join(argv)}: {said}")
                return Result(argv, 125, "", said)
        return await super().run(argv, **kw)


def with_secret(w):
    w.secrets = {"API_KEY": "notes-api-key"}
    return w


def prepared(monkeypatch, runner_args):
    w = with_secret(allowlisted())
    runner = Forgetful([], "a", **runner_args)
    log, _copied, _said, store, ops = updating(monkeypatch, w, runner=runner)
    runner.log = log
    ops.vault.store = store  # type: ignore[attr-defined]
    ops.vault.reveal = lambda _id: SECRET  # type: ignore[method-assign]
    return log, runner, store, ops, w


async def test_a_copy_whose_secrets_were_tidied_away_gets_them_again(monkeypatch):
    log, _runner, _store, ops, w = prepared(monkeypatch, {"lose": False})
    current = ops.workload("notes")
    target = w.model_copy(deep=True)
    side = ops.side("linux:a")[0]

    # The secrets are gone between the plan and the start: keep_secrets stores them again.
    original = backups.keep_secrets

    async def wiped(plan, runner_, vault):
        runner_.secrets.clear()  # what the new leader's tidying did
        await original(plan, runner_, vault)

    monkeypatch.setattr(backups, "keep_secrets", wiped)
    outcome = await ops._try_without_data(current, target, side)
    assert outcome.ok, outcome.error
    made = [x for x in log if "podman secret create" in x and "-api_key" in x]
    assert len(made) >= 2, "stored once, and again after they were gone"


async def test_when_the_secrets_cannot_be_stored_again_the_try_says_what_happened(monkeypatch):
    log, runner, _store, ops, w = prepared(monkeypatch, {"lose": True, "refuse": True})
    current = ops.workload("notes")
    side = ops.side("linux:a")[0]
    original = backups.keep_secrets

    async def wiped(plan, runner_, vault):
        runner.secrets.clear()
        runner.lost = True
        await original(plan, runner_, vault)

    monkeypatch.setattr(backups, "keep_secrets", wiped)
    outcome = await ops._try_without_data(current, w.model_copy(deep=True), side)
    assert not outcome.ok
    assert "secrets were lost when another node took over the job" in outcome.error
    assert "try the whole job again" in outcome.error
    assert not any("podman start upd-" in x and "-egress" not in x for x in log)
    assert not ops.store.list(backups.SANDBOX), "nothing is left for a new leader to remove"


async def test_podmans_own_words_for_a_lost_secret_become_the_clear_sentence(monkeypatch):
    _log, _runner, _store, ops, w = prepared(monkeypatch, {"lose": True})
    monkeypatch.setattr(backups, "keep_secrets", lambda *a, **k: asyncio.sleep(0))
    outcome = await ops._try_without_data(
        ops.workload("notes"), w.model_copy(deep=True), ops.side("linux:a")[0]
    )
    assert not outcome.ok
    assert "no secret with name" not in outcome.error
    assert "secrets were lost when another node took over the job" in outcome.error


async def test_every_try_has_a_copy_of_its_own_name(monkeypatch):
    """The node that lost the lead removes its copy when it notices; the try of the new
    leader must not be the one it removes."""
    log, _runner, _store, ops, w = prepared(monkeypatch, {"lose": False})
    names = set()
    for _ in range(2):
        before = len(log)
        await ops._try_without_data(
            ops.workload("notes"), w.model_copy(deep=True), ops.side("linux:a")[0]
        )
        names |= set(re.findall(r"upd-notes-[0-9a-f]{6}", " ".join(log[before:])))
    assert len(names) == 2


# -- the job engine: a job taken over with its copy's secrets gone ---------------------------


async def test_a_job_taken_over_with_its_trial_secrets_gone_fails_clearly_and_runs_again():
    from test_core import _engine

    state: dict = {}
    engine, _ = _engine(state)
    ran: list[str] = []

    async def update(params, ctx):
        ran.append("update")
        return {}

    engine.registry.register(
        FunctionAction("workload.update", "update", describe=lambda p: "u", execute=update)
    )
    job = await engine.preview(
        Job(title="t", category="update", target="workload/notes",
            steps=[Step(action="workload.update")]),
        auto_approve=True,
    )  # fmt: skip
    job.state, job.steps[0].state = JobState.RUNNING, StepState.RUNNING
    await engine._save(job)
    adopted = await engine.adopt(job.id)
    assert adopted.state == JobState.FAILED
    assert "trial copy" in adopted.message and "whole job again" in adopted.message
    assert adopted.steps[0].state == StepState.FAILED


async def test_a_secret_that_goes_while_the_copy_is_made_is_made_again(monkeypatch):
    """Seen live: the secret was removed between its creation and the creation of the
    container that uses it; the plan runs once more."""
    log, runner, _store, ops, w = prepared(monkeypatch, {"lose": False})
    once = []
    real = runner.run

    async def run(argv, **kw):
        if argv[:2] == ["podman", "create"] and not once and "-web" in " ".join(argv):
            once.append(1)
            runner.secrets.clear()
            raise RuntimeError('podman create: no secret with name or id "opstend-upd-notes-x"')
        return await real(argv, **kw)

    runner.run = run  # type: ignore[method-assign]
    outcome = await ops._try_without_data(
        ops.workload("notes"), w.model_copy(deep=True), ops.side("linux:a")[0]
    )
    assert once and outcome.ok, outcome.error
    assert len([x for x in log if "podman secret create" in x and "-api_key" in x]) == 2


@pytest.mark.parametrize(
    "nodes, said",
    [
        ({"a": "ready"}, "OpsTend was restarted during the job"),
        ({"a": "ready", "b": "left"}, "OpsTend was restarted during the job"),
        ({"a": "ready", "b": "ready"}, "when another node took over the job"),
        ({}, "when another node took over the job"),  # not known: nothing is claimed anew
    ],
)
async def test_a_stopped_trial_job_names_another_node_only_where_there_is_one(nodes, said):
    store = Store()
    for node, state in nodes.items():
        store.put("node", node, {"id": node, "state": state})
    engine = Engine(store, AuditLog(), ActionRegistry())
    job = Job(
        title="t",
        category="upgrade",
        target="notes",
        steps=[Step(action="workload.update", state=StepState.RUNNING)],
        state=JobState.RUNNING,
    )
    await engine._save(job)
    ended = await engine.give_up(job.id)
    assert ended.state == JobState.FAILED
    assert said in ended.message and "try the whole job again" in ended.message


async def test_on_a_single_server_gone_secrets_are_not_blamed_on_another_node(monkeypatch):
    _log, _runner, store, ops, w = prepared(monkeypatch, {"lose": True, "refuse": True})
    store.delete("node", "node-b")  # a server on its own
    monkeypatch.setattr(backups, "keep_secrets", lambda *a, **k: asyncio.sleep(0))
    outcome = await ops._try_without_data(
        ops.workload("notes"), w.model_copy(deep=True), ops.side("linux:a")[0]
    )
    assert not outcome.ok
    assert "secrets were gone before it started" in outcome.error
    assert "another node" not in outcome.error
