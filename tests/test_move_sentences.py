"""What OpsTend says during and after a move (#1241): how the application is, what OpsTend
still does by itself, and what a person can do."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from opstend.core.jobs import Job, JobError, JobState
from opstend.core.store import Store
from opstend.workloads import comeback, relocate, relocate_job, runtime_resume
from opstend.workloads.backends import proxmox_vm as pv
from opstend.workloads.models import Workload
from test_guest_vm import Api, Fleet
from test_relocate import Pulls, sides, target_for, workload
from test_runtime_resume import change
from test_vm_says_why import Clock, said_on_the_job

ENDED = "The node that ran this job stopped before it finished."


def job(store, state=JobState.FAILED, message=f"{ENDED} Check the target.", age_min=0, **kw):
    at = datetime.now(UTC) - timedelta(minutes=age_min)
    doc = Job(id="j1", title="Move Notes", category="deploy", target="workload/notes",
              state=state, message=message, updated_at=at, **kw)  # fmt: skip
    store.put("job", "j1", doc.model_dump(mode="json"))


def cut(monkeypatch, **kw):
    store, world, found = change(monkeypatch, running=set(), **kw)
    found = found.model_copy(update={"job": "j1"})
    store.put(comeback.RUNTIME, "notes", found.model_dump(mode="json"))
    return store, world, found


def said(store) -> str:
    return store.get("job", "j1")["message"]


@pytest.mark.parametrize(
    ("runtime", "running", "words"),
    [
        ("", True, "goes on running"),
        ("proxmox-lxc", True, "stands still until its data is copied"),
        ("", False, "is being moved right now. The job shows"),
    ],
)
def test_a_move_under_way_is_not_called_cut_off(monkeypatch, runtime, running, words):
    store, _world, found = cut(monkeypatch)
    before = {**found.before, "runtime": runtime}
    found = found.model_copy(update={"before": before, "was_running": running})
    store.put(comeback.RUNTIME, "notes", found.model_dump(mode="json"))
    job(store, JobState.RUNNING, "")
    text = comeback.held(store, "notes")
    assert words in text and "cut off" not in text


def test_a_cut_off_move_sends_a_person_to_both_places_only_when_one_has_to_decide(monkeypatch):
    store, _world, found = cut(monkeypatch)
    job(store)
    text = comeback.held(store, "notes")
    assert "by itself" in text and "Check both places" not in text
    store.put(comeback.RUNTIME, "notes", found.model_dump(mode="json") | {"asks": True})
    assert "Check both places" in comeback.held(store, "notes")


async def test_the_job_says_what_became_of_it(monkeypatch):
    store, world, found = cut(monkeypatch)
    noted = []
    world.audit = lambda *a: noted.append(a)
    job(store)
    await comeback.job_says(world, found)
    assert said(store).startswith(ENDED) and "is looking" in said(store) and not noted
    await runtime_resume.settle(world, found)
    assert said(store).startswith(ENDED) and "old place again" in said(store)
    assert "You can start the move again." in said(store) and "Check the target" not in said(store)
    assert noted == [("opstend", "job.settled", "workload/notes", "ok", "j1")]


async def test_the_job_names_the_clean_up_first_where_something_is_left(monkeypatch):
    store, world, found = cut(monkeypatch, ran=True)
    job(store)
    await runtime_resume.settle(world, found)
    assert store.get(relocate.KIND, "notes")["state"] == "left"
    assert "First remove what is left with “Clean up”" in said(store)


async def test_a_job_nobody_could_settle_in_time_asks_for_a_look(monkeypatch):
    store, world, found = cut(monkeypatch)
    job(store, message=f"{ENDED} OpsTend is looking what became of it and writes it here.",
        age_min=16)  # fmt: skip
    await comeback.job_says(world, found)
    assert said(store) == f"{ENDED} Check the target."


@pytest.mark.parametrize(
    "other",
    [
        {"state": JobState.SUCCEEDED, "message": "Done"},
        {"state": JobState.FAILED, "message": "The new VM reported no address."},
        {"state": JobState.FAILED, "message": "Ended by ada.", "ended_by": "ada"},
    ],
)
async def test_the_outcome_of_a_job_that_ended_otherwise_stays(monkeypatch, other):
    store, world, found = cut(monkeypatch)
    job(store, **other)
    await comeback.job_says(world, found, "anything")
    assert said(store) == other["message"]


async def test_the_pause_lasts_until_the_new_place_answers(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(relocate, "time", SimpleNamespace(monotonic=clock))
    real = relocate.manager.verify_ingress

    async def verify(*a, **kw):
        await clock.sleep(23.6)
        return await real(*a, **kw)

    monkeypatch.setattr(relocate.manager, "verify_ingress", verify)
    w = workload()
    old, new = sides([])
    record = await relocate.relocate(w, old, target_for(w, new), None, Pulls([]), settle=0)
    assert "down for about 24 s" in record.message and "is kept for" in record.message


@pytest.mark.parametrize("since", ["", "Updated: web 2.2."])
async def test_after_cleaning_up_nothing_is_said_of_the_old_copy(since):
    w = workload()
    w.message = since or "Moved. The old copy is kept for 14 days."
    docs = {("workload", w.id): w.model_dump(mode="json")}

    async def write(command):
        docs[(command["kind"], command["id"])] = command["data"]

    store = SimpleNamespace(get=lambda kind, ident: docs.get((kind, ident)))
    clean = relocate_job.Clean(SimpleNamespace(store=store, write=write))
    await clean._say_no_more(SimpleNamespace(
        workload=w.id, message="Moved. The old copy is kept for 14 days."))  # fmt: skip
    assert Workload.model_validate(docs[("workload", w.id)]).message == since


@pytest.mark.parametrize("moving", [True, False])
def test_a_move_without_an_address_offers_only_what_there_is(monkeypatch, moving):
    told = said_on_the_job(monkeypatch)
    clock = Clock()
    b = pv.ProxmoxVmBackend(Api(agent_after=10**6), Fleet(), sleep=clock.sleep, clock=clock)
    with pytest.raises(JobError) as failed:
        asyncio.run(b.wait_address("pve1", 9700, "bc:24:11:aa:bb:cc", moving=moving))
    for text in (str(failed.value), told[1]):
        assert "DHCP" in text
        assert ("fixed address" in text) is not moving
        assert ("stays in its old place" in text) is moving


@pytest.mark.parametrize("days", [0, 1, 14])
@pytest.mark.parametrize("ports", [True, False])
@pytest.mark.parametrize("runtime", ["proxmox-lxc", "proxmox-vm", "libvirt-vm"])
async def test_without_a_hold_time_nobody_is_promised_a_way_back(monkeypatch, runtime, ports, days):
    """With 0 days the old copy goes at once: a person must not say yes to a way back."""

    async def nothing(*_a):
        return []

    monkeypatch.setattr(relocate_job, "refusal", lambda *a: "")
    monkeypatch.setattr(relocate_job, "ports_can_be_kept", nothing)
    monkeypatch.setattr(relocate_job.guest_reach, "notes", nothing)
    monkeypatch.setattr(relocate_job, "_port_in_use", lambda *a: ports)
    monkeypatch.setattr(relocate_job.Relocate, "_offered", lambda self, w: {})
    store = Store(":memory:")
    store.put("workload", "notes", workload(id="notes", name="Notes"))
    move = relocate_job.Relocate(SimpleNamespace(store=store))
    said = await move.preview({"workload": "notes", "runtime": runtime, "hold_days": days}, None)
    now = "is deleted as soon as Notes runs in the new place. After that there is no way back"
    assert (now in said) is (days == 0)
    assert ("one click brings it back" in said) is (days > 0)
    # What else it says is the same for every hold time.
    assert ("Its ports on the host stay" in said) is (ports or runtime == "proxmox-lxc")
    assert ("by DHCP" in said) is (ports and runtime == "proxmox-vm")
    shown = relocate.preview(
        workload(), runtime, from_runtime="podman", target_host_name="a", data_bytes=None,
        stateless=False, hold_days=days,
    )  # fmt: skip
    assert ("no way back" in shown["old_copy"]["text"]) is (days == 0)
    assert ("one click" in shown["old_copy"]["text"]) is (days > 0)
