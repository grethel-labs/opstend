"""OpsTend proposes its own update (#844): one rollout to the newest release that is old
enough, approved by a person unless the fleet says otherwise, never doubled."""

from datetime import UTC, datetime, timedelta

import httpx
import pytest

from opstend import notify
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.models import Node
from opstend.core.policy import PRESETS, Autonomy, Category, Governor, Policy, preset
from opstend.core.store import Store
from opstend.core.windows import Window
from opstend.runtime import Runtime
from opstend.selfmanage import own_update
from opstend.selfmanage.reconciler import Reconciler
from opstend.updates import releases

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat()


LISTED = [["1.3.0", _ago(0.2)], ["1.2.0", _ago(2)], ["1.1.0", _ago(5)]]


def _note(listed=LISTED, error=""):
    return {"releases": listed, "error": error, "latest": "1.3.0", "checked_at": _ago(0)}


def _node(name: str, version: str = "1.0.0", **more) -> Node:
    more.setdefault("features", ["self-update"])
    return Node(id=f"node-{name}", name=name, address="x", version=version, **more)


def _engine() -> Engine:
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    reg.register(FunctionAction(own_update.ACTION, "upgrade", describe=lambda p: "u", execute=ok))
    return Engine(Store(), AuditLog(), reg)


def _propose(jobs=(), *, nodes=None, wait=1.0, skip="", note=None):
    return own_update.propose(
        note=_note() if note is None else note,
        nodes=nodes if nodes is not None else [_node("a"), _node("b")],
        jobs=list(jobs),
        wait=wait,
        skip=skip,
        voters=["node-a", "node-b"],
        weak=None,
        weak_host=None,
        leader="node-a",
        now=NOW,
    )


def test_one_rollout_to_the_newest_release_that_is_old_enough_across_all_nodes():
    (p,) = _propose()
    assert p.category == Category.OPSTEND
    assert p.key.startswith("opstend-update:1.2.0:")
    assert [s.params for s in p.steps] == [
        {"node": "node-b", "version": "1.2.0"},
        {"node": "node-a", "version": "1.2.0"},  # the leader last
    ]
    assert not any("interrupt" in s.params for s in p.steps)


def test_without_a_wait_the_newest_one():
    (p,) = _propose(wait=0)
    assert p.key.startswith("opstend-update:1.3.0:")


def test_nothing_once_every_node_has_it():
    assert _propose(nodes=[_node("a", "1.2.0")]) == []


def test_a_node_that_cannot_update_itself_or_is_away_is_named():
    (p,) = _propose(nodes=[_node("a", features=[]), _node("b", state="down")])
    assert "a is too old to update itself" in p.reason
    assert "b cannot be reached" in p.reason


def test_the_rules_ask_a_person_also_where_feature_updates_run_by_themselves():
    stored = Policy.model_validate({"autonomy": {c: "auto" for c in ("patch", "upgrade")}})
    assert stored.autonomy[Category.OPSTEND] == Autonomy.PROPOSE
    assert Policy().autonomy[Category.OPSTEND] == Autonomy.PROPOSE


def test_a_fleet_on_full_automation_stays_asked_until_a_person_picks_it_again():
    before = {c.value: "auto" for c in Category if c is not Category.OPSTEND}
    old = Policy.model_validate({"autonomy": before})
    assert old.autonomy[Category.OPSTEND] == Autonomy.PROPOSE
    assert preset("full", old).autonomy[Category.OPSTEND] == Autonomy.AUTO
    assert PRESETS["careful"][Category.OPSTEND] == Autonomy.PROPOSE
    assert PRESETS["balanced"][Category.OPSTEND] == Autonomy.PROPOSE


async def _act(engine: Engine, proposals, policy: Policy | None = None):
    r = Reconciler(Governor(policy or Policy()), engine)
    await r.act(proposals, NOW)
    return r


def _aged(engine: Engine, hours: float) -> None:
    for job in engine.list():
        job.created_at = NOW - timedelta(hours=hours)
        engine.store.put("job", job.id, job.model_dump(mode="json"))


NEWER = [["1.3.0", _ago(1.5)], *LISTED[1:]]  # old enough for the default wait


async def test_a_newer_release_replaces_the_waiting_proposal_only_after_a_day():
    engine = _engine()
    await _act(engine, _propose())
    _aged(engine, 23)
    await _act(engine, _propose(engine.list(), note=_note(NEWER)))
    (job,) = engine.list()
    assert job.idempotency_key.split(":")[1] == "1.2.0"
    _aged(engine, 25)
    await _act(engine, _propose(engine.list(), note=_note(NEWER)))
    waiting = [j for j in engine.list() if j.state == JobState.AWAITING_APPROVAL]
    assert [j.idempotency_key.split(":")[1] for j in waiting] == ["1.3.0"]


@pytest.mark.parametrize(
    "change",
    [
        {"wait": 0},  # a person changed the wait
        {"nodes": [_node("a"), _node("b"), _node("c")]},  # a node joined
        {"nodes": [_node("a"), _node("b", "1.3.0")]},  # a node is further already
    ],
)
async def test_a_waiting_proposal_that_no_longer_fits_is_replaced_at_once(change):
    engine = _engine()
    await _act(engine, _propose())
    (before,) = engine.list()
    await _act(engine, _propose(engine.list(), note=_note(NEWER), **change))
    assert engine.get(before.id).state == JobState.CANCELLED


def test_the_replacement_is_told_at_most_once_a_week():
    def item(job: str) -> notify.Item:
        return notify.Item(
            "job:opstend-update", "t", "d", "/", False, about=job, settle=False,
            renew=timedelta(days=7),
        )  # fmt: skip

    ready, state = notify.due([item("a")], {}, NOW)
    state["job:opstend-update"]["sent"] = True
    assert [i.about for i in ready] == ["a"]
    for days, told in ((1, []), (6, []), (7, ["b"])):
        ready, _ = notify.due([item("b")], state, NOW + timedelta(days=days))
        assert [i.about for i in ready] == told
    assert notify.due([item("a")], state, NOW + timedelta(days=30))[0] == []  # the same one
    assert notify.due([], state, NOW)[1] == {}  # answered: the next one is new


@pytest.mark.parametrize("level", ["propose", "observe"])
async def test_a_rollout_the_rules_planned_asks_again_once_they_no_longer_allow_it(level):
    rt = Runtime(Config(), demo=True)

    async def write(command):  # a demo node on its own has no leader to write through
        return rt.store.apply(command)

    rt.write = write
    rt.engine._writer = write
    night = Window(start="03:00", duration_minutes=60, timezone="UTC")
    auto = Policy(autonomy={**PRESETS["full"]}, window=night)
    await rt.save_policy(auto)
    node = rt.fleet().nodes()[0]
    made = Job(
        title="u", category=Category.OPSTEND, target="fleet", requested_by="system",
        idempotency_key="opstend-update:9.0.0:x:1",
        not_before=datetime.now(UTC) + timedelta(hours=5),
        steps=[Step(action=own_update.ACTION, params={"node": node.id, "version": "9.0.0"})],
    )  # fmt: skip
    job = await rt.engine.preview(made, auto_approve=True)
    assert job.state == JobState.SCHEDULED and job.by_policy
    await rt.save_policy(auto.model_copy(update={"autonomy": {**auto.autonomy, "opstend": level}}))
    await rt._follow_policy()
    assert rt.engine.get(job.id).state == JobState.AWAITING_APPROVAL


async def test_the_same_proposal_after_another_controller_takes_over():
    engine = _engine()
    await _act(engine, _propose())
    await _act(engine, _propose(engine.list()))  # a new leader knows nothing but the jobs
    assert len(engine.list()) == 1


async def test_an_approved_rollout_is_never_replaced_nor_doubled():
    engine = _engine()
    await _act(engine, _propose())
    (job,) = engine.list()
    await engine.approve(job.id, "ann", job.fingerprint, in_person=True)
    assert engine.get(job.id).state == JobState.SCHEDULED
    assert _propose(engine.list(), wait=0) == []
    await _act(engine, [])
    assert engine.get(job.id).state == JobState.SCHEDULED
    assert len(engine.list()) == 1


async def test_a_planned_rollout_of_the_rules_is_kept_for_its_window():
    engine = _engine()
    night = Window(start="03:00", duration_minutes=60, timezone="UTC")  # closed at NOW
    r = Reconciler(Governor(Policy(autonomy={**PRESETS["full"]}, window=night)), engine)
    await r.act(_propose(), NOW)
    (job,) = engine.list()
    assert job.state == JobState.SCHEDULED and job.not_before > NOW
    await r.act([], NOW)  # not wanted any more, and still not taken back
    assert engine.get(job.id).state == JobState.SCHEDULED


async def test_a_release_turned_down_does_not_come_back_but_the_next_one_does():
    engine = _engine()
    await _act(engine, _propose())
    (job,) = engine.list()
    await engine.reject(job.id, "ann")
    skip = own_update.declined(engine.list(), "")
    assert skip == "1.2.0"
    assert _propose(engine.list(), skip=skip) == []
    (p,) = _propose(engine.list(), skip=skip, wait=0)
    assert p.key.startswith("opstend-update:1.3.0:")


async def test_a_failed_rollout_is_not_tried_again_until_a_person_makes_it_work():
    engine = _engine()
    await _act(engine, _propose())
    (job,) = engine.list()
    job.state = JobState.FAILED
    job.steps[0].state = "failed"
    skip = own_update.declined([job], "")
    assert skip == "1.2.0"
    assert own_update.declined([], skip) == "1.2.0"  # the job may be forgotten
    worked = job.model_copy(deep=True)
    worked.state, worked.updated_at = JobState.SUCCEEDED, job.updated_at + timedelta(minutes=1)
    assert own_update.declined([job, worked], skip) == ""


def test_while_the_releases_cannot_be_read_nothing_new_is_proposed():
    assert _propose(note=_note(error="ConnectError: x")) == []
    assert _propose(note={"checked_at": _ago(0)}) == []


async def test_the_waiting_proposal_stays_while_the_releases_cannot_be_read():
    engine = _engine()
    await _act(engine, _propose())
    await _act(engine, _propose(engine.list(), note=_note(error="ConnectError: x")))
    assert [j.state for j in engine.list()] == [JobState.AWAITING_APPROVAL]


def test_how_far_the_fleet_lags():
    status = own_update.status(_note(), [_node("a", "1.1.0"), _node("b", "1.3.0")], NOW)
    assert status == {
        "behind": True,
        "releases": 2,
        "days": 2,
        "unknown": False,
        "lost": [],
        "too_old": [],
    }
    assert not own_update.status(_note(), [_node("a", "1.3.0")], NOW)["behind"]
    assert own_update.status(_note(error="x"), [_node("a", "1.3.0")], NOW)["unknown"]
    assert own_update.status({}, [_node("a")], NOW) is None


def _release(version: str, days: float):
    wheel = f"opstend-{version}-py3-none-any.whl"
    return {
        "tag_name": f"v{version}",
        "published_at": _ago(days),
        "assets": [
            {"name": n, "browser_download_url": f"https://x/{n}"}
            for n in (wheel, "SHA256SUMS", "SHA256SUMS.sigstore.json")
        ],
    }


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_look_lists_every_release_after_the_oldest_node_over_several_pages():
    pages = {
        "1": [_release(f"1.{i}.0", 1) for i in range(150, 50, -1)],
        "2": [_release(f"1.{i}.0", 2) for i in range(50, 0, -1)],
    }
    asked = []

    def handler(request):
        asked.append(request.url.params.get("page"))
        return httpx.Response(200, json=pages[request.url.params.get("page", "1")])

    note = releases.look(client=_client(handler), since="1.10.0")
    assert note["latest"] == "1.150.0"
    assert len(note["releases"]) == 140
    assert asked == ["1", "2"]


def test_a_look_that_fails_or_is_refused_keeps_what_was_listed():
    before = {"channel": "stable", "releases": LISTED}

    def gone(request):
        raise httpx.ConnectError("no")

    failed = releases.look(client=_client(gone), since="1.0.0", before=before)
    assert failed["error"] and failed["releases"] == LISTED

    def refused(request):
        if request.url.host == "api.github.com":
            return httpx.Response(429)
        if request.method == "HEAD":
            return httpx.Response(200)
        return httpx.Response(302, headers={"location": "https://github.com/x/releases/tag/v1.3.0"})

    limited = releases.look(client=_client(refused), since="1.0.0", before=before)
    assert limited["latest"] == "1.3.0" and limited["releases"] == LISTED
    assert "releases" not in releases.look(client=_client(refused), since="1.0.0")
