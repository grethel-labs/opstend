"""What a first enabling leaves behind when it cannot take everything back (#749): noted
before the first write, offered as a job a person approves, and only what the job wrote and
nobody changed since is taken away. A firewall is never turned on."""

from __future__ import annotations

import asyncio
import itertools
from typing import Any

import pytest

from opstend.core.jobs import ActionRegistry, Engine, Job, JobError, JobState, Step
from opstend.core.policy import Autonomy, Category, Governor, Policy
from opstend.proxmox import firewall, firewall_left
from opstend.proxmox.firewall import Level, Place
from opstend.selfmanage.reconciler import Observations, Reconciler
from test_proxmox_firewall_confirm import House, turn_on
from test_proxmox_firewall_job import CLUSTER

DATACENTER = Place("cluster")


async def level(house: House, place: Place = DATACENTER) -> Level:
    return await firewall.read_level(house.fake.client(), place)


def registered(house: House) -> None:
    house.now = 1000.0
    house.cleanup = firewall_left.FirewallCleanup(house.rt)
    house.cleanup.clock = lambda: house.now
    house.rt.engine.registry.register(house.cleanup)


async def survey(house: House, after: float = firewall_left.LOOK_EVERY):
    """One round of the automation, `after` seconds after the one before."""
    house.now += after
    return await house.cleanup.survey()


def reads(monkeypatch) -> list[str]:
    """Which notes Proxmox is asked about."""
    asked: list[str] = []
    real = firewall_left.look

    async def counting(pve, note):
        asked.append(note["id"])
        return await real(pve, note)

    monkeypatch.setattr(firewall_left, "look", counting)
    return asked


async def left_behind(house: House, monkeypatch) -> str:
    """The job ran out of time while Proxmox did not answer."""
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    real = firewall.read_level

    async def silent(*_args):
        raise OSError("no route to host")

    monkeypatch.setattr(firewall, "read_level", silent)
    house.timer_fires()
    await task
    monkeypatch.setattr(firewall, "read_level", real)
    registered(house)
    return job


def notes(house: House) -> list[dict[str, Any]]:
    return house.rt.store.list(firewall_left.KIND)


async def proposed(house: House, job: str) -> str:
    """The cleanup job as the automation would make it, previewed."""
    reconciler = Reconciler(Governor(Policy()), house.rt.engine)
    offers, _ = await survey(house)
    await reconciler.act(reconciler.propose(Observations(firewall_left=offers)))
    [made] = [j for j in house.rt.engine.list(open_only=True) if j.id != job]
    return made.id


async def cleaned(house: House, job: str):
    made = house.rt.engine.get(job)
    await house.rt.engine.approve(job, "anna", made.fingerprint, in_person=True)
    return await house.run(job)


async def test_what_was_written_is_noted_before_and_goes_with_success(tmp_path):
    house = House(tmp_path)
    seen: list[int] = []
    house.agent.on_arm.append(lambda: seen.append(len(notes(house))))
    job = await house.approved(turn_on(confirm="opstend"), person="")
    done = await house.run(job)
    assert done.state == JobState.SUCCEEDED and seen == [1] and notes(house) == []


async def test_without_the_note_nothing_is_written(tmp_path, monkeypatch):
    house = House(tmp_path)
    before = await level(house)
    job = await house.approved(turn_on())

    async def refused(*_args):
        raise OSError("no quorum")

    monkeypatch.setattr(firewall_left, "keep", refused)
    done = await house.run(job)
    assert done.state == JobState.FAILED
    assert "nothing was changed: no quorum" in done.steps[0].error
    assert (await level(house)) == before and not house.agent.requests


async def test_a_clean_take_back_leaves_no_note(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    task = house.run(job)
    await house.until_ready(job)
    house.timer_fires()
    assert (await task).state == JobState.ROLLED_BACK
    assert notes(house) == []


async def test_what_stayed_is_offered_once_and_taken_away_when_approved(tmp_path, monkeypatch):
    house = House(tmp_path)
    before = await level(house)
    job = await left_behind(house, monkeypatch)
    assert (await level(house)).rules, "the rules stayed"
    reconciler = Reconciler(Governor(Policy()), house.rt.engine)
    for _ in range(3):
        offers, _unread = await survey(house)
        await reconciler.act(reconciler.propose(Observations(firewall_left=offers)))
    [made] = [j for j in house.rt.engine.list(open_only=True) if j.id != job]
    assert made.state == JobState.AWAITING_APPROVAL
    effect = made.steps[0].effect
    assert "- IP set opstend-management" in effect and "8006" in effect
    assert "Whether the firewall is on is not changed." in effect
    done = await cleaned(house, made.id)
    assert done.state == JobState.SUCCEEDED
    after = await level(house)
    assert (after.options, after.rules, after.ipsets) == (
        before.options, before.rules, before.ipsets,
    )  # fmt: skip
    assert notes(house) == []
    for _ in range(3):  # later rounds offer nothing
        offers, _unread = await survey(house)
        await reconciler.act(reconciler.propose(Observations(firewall_left=offers)))
    assert house.rt.engine.list(open_only=True) == []


async def test_what_was_changed_since_stays_and_says_why(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    cluster = house.fake.level("/cluster/firewall")
    cluster.ipsets["opstend-management"].append(
        {"cidr": "10.9.0.0/24", "nomatch": False, "comment": ""}
    )
    made = await proposed(house, job)
    effect = house.rt.engine.get(made).steps[0].effect
    assert "IP set opstend-management: changed since" in effect
    assert (await cleaned(house, made)).state == JobState.SUCCEEDED
    after = await level(house)
    assert after.rules == [] and "opstend-management" in after.ipsets


async def test_a_set_a_persons_rule_uses_stays(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    own = {"type": "in", "action": "ACCEPT", "source": "+opstend-management", "enable": 1}
    house.fake.level("/nodes/cn-1/firewall").rules.append(dict(own))
    made = await proposed(house, job)
    assert "used by a rule that stays" in house.rt.engine.get(made).steps[0].effect
    assert (await cleaned(house, made)).state == JobState.SUCCEEDED
    assert "opstend-management" in (await level(house)).ipsets


async def test_it_is_not_taken_away_once_the_firewall_is_on(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    house.fake.level("/cluster/firewall").options["enable"] = "1"
    assert await survey(house) == ([], set())
    done = await cleaned(house, made)
    assert done.state == JobState.FAILED and "on now" in done.steps[0].error
    assert (await level(house)).rules and notes(house)


async def test_it_stops_when_the_level_changed_after_the_preview(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    house.fake.level("/cluster/firewall").rules.pop()
    done = await cleaned(house, made)
    assert done.state == JobState.FAILED and "changed after the preview" in done.steps[0].error


FOREIGN = {"type": "in", "action": "DROP", "proto": "tcp", "dport": "4444", "enable": 1}


async def test_a_rule_put_on_top_after_the_preview_stops_it(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    rules = house.fake.level("/cluster/firewall").rules
    rules.insert(0, dict(FOREIGN))
    before = [dict(r) for r in rules]
    done = await cleaned(house, made)
    assert done.state == JobState.FAILED and "changed after the preview" in done.steps[0].error
    assert rules == before and notes(house)


async def test_a_rule_put_on_top_while_it_runs_is_never_hit(tmp_path, monkeypatch):
    """Between reading a position and deleting it: Proxmox refuses by its digest."""
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    rules = house.fake.level("/cluster/firewall").rules
    ours = len(rules)

    def someone_else(level, rest):
        if rest.startswith("/rules/") and FOREIGN not in level.rules:
            level.rules.insert(0, dict(FOREIGN))

    house.fake.on_delete.append(someone_else)
    done = await cleaned(house, made)
    assert done.state == JobState.FAILED and "nothing further" in done.steps[0].error
    assert FOREIGN in rules and len(rules) == ours + 1 and notes(house)


async def test_no_policy_approves_it(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    free = Policy(autonomy={c: Autonomy.AUTO for c in Category})
    reconciler = Reconciler(Governor(free), house.rt.engine)
    offers, _ = await survey(house)
    await reconciler.act(reconciler.propose(Observations(firewall_left=offers)))
    [made] = [j for j in house.rt.engine.list(open_only=True) if j.id != job]
    assert made.state == JobState.AWAITING_APPROVAL


async def test_without_the_mark_for_a_person_it_is_no_job(tmp_path, monkeypatch):
    """Asked for by hand without the mark, the engine would take a token's approval."""
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    step = Step(action=firewall_left.ACTION, params={"note": job})
    with pytest.raises(JobError, match="person"):
        await house.rt.engine.preview(
            Job(
                title="x",
                target=f"pve:{CLUSTER}",
                category=Category.NETWORK,
                steps=[step],
                requested_by="token:ci",
            )
        )


async def test_a_node_that_does_not_know_it_loses_nothing(tmp_path, monkeypatch):
    """Mixed versions: an older leader takes the offer back and keeps the note."""
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    older = Engine(house.rt.store, house.rt.audit, ActionRegistry(), writer=house.rt.write)
    with pytest.raises(JobError):
        await older.approve(made, "anna", older.get(made).fingerprint, in_person=True)
    assert older.get(made).state != JobState.FAILED and notes(house)
    await Reconciler(Governor(Policy()), older).act([])
    assert older.get(made).state == JobState.CANCELLED and notes(house)
    assert await proposed(house, job) != made


async def test_a_note_is_read_every_few_minutes_not_every_round(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    asked = reads(monkeypatch)
    first = await survey(house, after=0)
    assert [o["note"] for o in first[0]] == [job] and asked == [job], "at once after the job"
    for _ in range(14):
        assert await survey(house, after=20) == first, "the offer stands between the looks"
    assert asked == [job]
    await survey(house, after=20)
    assert asked == [job, job]


async def test_the_looks_grow_apart_while_proxmox_does_not_answer(tmp_path, monkeypatch):
    house = House(tmp_path)
    await left_behind(house, monkeypatch)
    at: list[float] = []

    async def silent(*_args):
        at.append(house.now)
        raise OSError("no route to host")

    monkeypatch.setattr(firewall_left, "look", silent)
    for _ in range(400):
        assert await survey(house, after=20) == ([], {f"pve:{CLUSTER}"})
    gaps = [b - a for a, b in itertools.pairwise(at)]
    assert gaps[:5] == [300, 600, 1200, 1800, 1800]


async def test_the_notes_of_a_round_share_one_time_budget(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    [note] = notes(house)
    await house.rt.write(
        {"op": "put", "kind": firewall_left.KIND, "id": "other", "data": note | {"id": "other"}}
    )
    asked: list[str] = []

    async def hangs(_pve, found):
        asked.append(found["id"])
        await asyncio.sleep(60)

    monkeypatch.setattr(firewall_left, "look", hangs)
    monkeypatch.setattr(firewall_left, "ROUND_SECONDS", 0.05)
    async with asyncio.timeout(5):
        assert (await survey(house, after=0))[1] == {f"pve:{CLUSTER}"}
        assert len(asked) == 1, "the first used the round's time"
        await survey(house, after=20)
    assert sorted(asked) == sorted([job, "other"]), "the other one has its turn next"


async def test_nothing_left_offers_nothing_and_drops_the_note(tmp_path, monkeypatch):
    house = House(tmp_path)
    await left_behind(house, monkeypatch)
    cluster = house.fake.level("/cluster/firewall")
    cluster.rules.clear()
    cluster.ipsets.clear()
    assert await survey(house) == ([], set())
    assert notes(house) == []


async def test_a_system_that_does_not_answer_keeps_what_waits(tmp_path, monkeypatch):
    house = House(tmp_path)
    await left_behind(house, monkeypatch)

    async def silent(*_args):
        raise OSError("no route to host")

    monkeypatch.setattr(firewall, "read_level", silent)
    assert await survey(house) == ([], {f"pve:{CLUSTER}"})
    assert notes(house)


async def test_nobody_but_a_person_approves_it(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = house.rt.engine.get(await proposed(house, job))
    for actor in ("policy", "zorec", "token:ci"):
        with pytest.raises(JobError):
            await house.rt.engine.approve(made.id, actor, made.fingerprint)
    assert house.rt.engine.get(made.id).state == JobState.AWAITING_APPROVAL


async def test_declined_it_is_not_offered_again_also_after_a_restart(tmp_path, monkeypatch):
    house = House(tmp_path)
    job = await left_behind(house, monkeypatch)
    made = await proposed(house, job)
    await house.rt.engine.reject(made, "anna")
    await house.restart()
    registered(house)
    reconciler = Reconciler(Governor(Policy()), house.rt.engine)
    assert await survey(house) == ([], set())
    assert notes(house) == [], "declined: nothing is read for it any more"
    assert reconciler.propose(Observations(firewall_left=[])) == []


async def test_the_note_stays_with_the_job_for_the_node_that_leads_next(tmp_path):
    house = House(tmp_path)
    job = await house.approved(turn_on())
    house.run(job)
    await house.until_ready(job)
    registered(house)
    assert [n["id"] for n in notes(house)] == [job]
    assert await survey(house) == ([], set()), "the job still runs"
    await house.restart()
    await house.rt.engine.adopt(job)
    task = house.run(job)
    await house.until_ready(job)
    house.timer_fires()
    assert (await task).state == JobState.ROLLED_BACK and notes(house) == []


def lists(**ipsets: list[str]) -> Level:
    return Level(
        {},
        [],
        ipsets={
            k: [{"cidr": c, "nomatch": False, "comment": ""} for c in v] for k, v in ipsets.items()
        },
    )


def test_from_a_set_that_was_there_only_the_jobs_entries_go():
    before = lists(s=["10.0.0.0/8"])
    written = lists(s=["10.0.0.0/8", "10.1.0.0/16"])
    now = lists(s=["10.0.0.0/8", "10.1.0.0/16", "10.2.0.0/16"])
    left = firewall_left.leftover(DATACENTER, before, written, now, [])
    assert [(o.method, o.path) for o in left.ops] == [
        ("delete", "/cluster/firewall/ipset/s/10.1.0.0%2F16")
    ]
    assert left.stays == ["IP set s: 10.0.0.0/8: was there before"]


def test_what_cannot_be_checked_for_use_stays():
    left = firewall_left.leftover(
        DATACENTER, lists(), lists(s=["10.0.0.1"]), lists(s=["10.0.0.1"]), None
    )
    assert left.ops == [] and "could not be read" in left.stays[0]


def test_an_option_goes_back_only_while_it_holds_what_was_written():
    before = Level({"policy_in": "ACCEPT"}, [])
    written = Level({"policy_in": "DROP", "log_ratelimit": "x", "enable": "1"}, [])
    now = Level({"policy_in": "DROP", "log_ratelimit": "y"}, [])
    left = firewall_left.leftover(DATACENTER, before, written, now, [])
    assert [(o.method, o.data) for o in left.ops] == [("put", {"policy_in": "ACCEPT"})]
    assert left.stays == ["Option log_ratelimit: changed since"]
