"""Connecting as a job: the sign-in waits sealed until a person approves, and is gone
whatever becomes of the job."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

from datetime import UTC, datetime, timedelta

import pytest

from opstend.core.jobs import JobState
from opstend.subscriptions import vault
from opstend.subscriptions.vault import job, setup
from opstend.subscriptions.vault.setup import SetupFailed
from test_openbao import managed, rt  # noqa: F401 - the fixture
from test_vault_snapshot import bao  # noqa: F401 - the fixture
from vaultfake import CLIENT_ID, CLIENT_SECRET, PASSWORD, with_vaultwarden

PATH = "services/password-manager"
SECRETS = (CLIENT_SECRET, PASSWORD)


def lead(rt):
    """The engine of the fixture's runtime, as on the leader."""
    rt.engine._writer, rt.engine._is_leader = rt.write, lambda: True


@pytest.fixture
async def ready(rt, bao):
    await managed(rt)
    lead(rt)
    return rt, with_vaultwarden(rt), bao


def body(**changes):
    given = {"connected": True, "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
             "password": PASSWORD}  # fmt: skip
    return job.Connection(**{**given, **changes})


def staged(rt):
    return rt.store.list(job.STAGED)


def ours(rt):
    return [j for j in rt.engine.list() if j.target == job.TARGET]


def written(rt):
    """Everything that is kept or shown about jobs, outside the sealed value itself."""
    jobs = [j.model_dump(mode="json") for j in ours(rt)]
    return f"{jobs} {rt.audit.entries()} {staged(rt)} {body()!r} {body()}"


async def approved(rt, proposed):
    await rt.engine.approve(proposed.id, "ada")
    return await rt.engine.run(proposed.id)


async def test_the_sign_in_waits_sealed_for_a_person(ready):
    rt, run, _bao = ready
    proposed = await job.request(rt, "ada", body())
    assert proposed.state == JobState.AWAITING_APPROVAL and proposed.approved_by is None
    assert "OpsTend" in proposed.steps[0].effect
    assert len(staged(rt)) == 1 and run.calls == [], "nothing signs in before the approval"
    assert not any(s in written(rt) for s in SECRETS)


async def test_approved_it_connects_and_nothing_stays_behind(ready):
    rt, _run, bao = ready
    done = await approved(rt, await job.request(rt, "ada", body()))
    assert done.state == JobState.SUCCEEDED, done.message
    assert vault.vault_source(rt) is not None and staged(rt) == []
    assert bao.data[PATH]["data"]["password"] == PASSWORD
    assert not any(s in written(rt) for s in SECRETS)


async def test_declined_leaves_nothing(ready):
    rt, run, _bao = ready
    proposed = await job.request(rt, "ada", body())
    await rt.engine.reject(proposed.id, "ada", "no")
    assert staged(rt) == [] and run.calls == [] and setup.connection(rt) is None


async def test_withdrawn_leaves_nothing(ready):
    rt, _run, _bao = ready
    proposed = await job.request(rt, "ada", body())
    await rt.engine.withdraw(proposed.id, "made-up reason")
    assert staged(rt) == []


async def test_failed_leaves_nothing_and_says_why(ready):
    rt, run, _bao = ready
    run.error = "wrong_password"
    done = await approved(rt, await job.request(rt, "ada", body()))
    assert done.state == JobState.FAILED
    assert "master password" in done.steps[0].error
    assert staged(rt) == [] and setup.connection(rt) is None
    assert not any(s in written(rt) for s in SECRETS)


async def test_a_second_request_replaces_the_first(ready):
    rt, _run, _bao = ready
    first = await job.request(rt, "ada", body())
    second = await job.request(rt, "ada", body(organisation="Home"))
    assert second.id != first.id
    assert rt.engine.get(first.id).state == JobState.CANCELLED
    assert [d["id"] for d in staged(rt)] == [second.steps[0].params["staged"]]


@pytest.mark.parametrize(
    ("changes", "code"),
    [({"client_id": "organization.made-up"}, "not_an_api_key"),
     ({"client_secret": ""}, "not_an_api_key"), ({"password": ""}, "not_an_api_key")],
)  # fmt: skip
async def test_what_cannot_work_is_refused_before_a_job_is_made(ready, changes, code):
    rt, _run, _bao = ready
    with pytest.raises(SetupFailed) as caught:
        await job.request(rt, "ada", body(**changes))
    assert caught.value.code == code
    assert staged(rt) == [] and ours(rt) == []


async def test_without_a_password_manager_there_is_nothing_to_connect(rt, bao):
    await managed(rt)
    lead(rt)
    with pytest.raises(SetupFailed) as caught:
        await job.request(rt, "ada", body())
    assert caught.value.code == "no_password_manager" and staged(rt) == []


async def test_disconnecting_is_a_job_too(ready):
    rt, _run, bao = ready
    await approved(rt, await job.request(rt, "ada", body()))
    proposed = await job.request(rt, "ada", job.Connection(connected=False))
    assert proposed.state == JobState.AWAITING_APPROVAL and vault.vault_source(rt) is not None
    done = await approved(rt, proposed)
    assert done.state == JobState.SUCCEEDED, done.message
    assert vault.vault_source(rt) is None and PATH not in bao.data


async def test_the_run_clears_what_no_job_waits_for_and_reads_nothing_itself(ready):
    """The read of the regular run is `subscriptions.changes.tick` (test_subscriptions_changes)."""
    rt, run, _bao = ready
    await job.tick(rt)
    assert run.calls == []
    await leftover(rt, "gone", age=timedelta(hours=1))
    proposed = await job.request(rt, "ada", body())
    await job.tick(rt)
    assert [d["id"] for d in staged(rt)] == [proposed.steps[0].params["staged"]]
    await approved(rt, proposed)
    before = len(run.calls)
    await job.tick(rt)
    assert len(run.calls) == before


async def leftover(rt, staged, age):
    """A sign-in no job waits for, written `age` ago."""
    doc = rt.vault.inside(staged, "x", "made-up", job.STAGED)
    doc["updated_at"] = (datetime.now(UTC) - age).isoformat()
    await rt.write({"op": "put", "kind": job.STAGED, "id": staged, "data": doc})


async def test_the_run_leaves_a_sign_in_whose_job_is_only_about_to_be_made(ready):
    """`request` writes the sign-in, then the job: the tick may fall between the two."""
    rt, _run, _bao = ready
    await leftover(rt, "young", age=timedelta(seconds=30))
    await job.tick(rt)
    assert [d["id"] for d in staged(rt)] == ["young"]


def test_every_code_has_a_sentence():
    for code in job.CODES:
        assert job.sentence(code).endswith("."), code
