"""Another controller took an installation over: what the new one says about the virtual
machine it was making, and discarding a draft with a machine left unfinished (#966)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from opstend.core.jobs import Job, JobError, JobState, Step, StepState
from opstend.workloads import declined, guests, lost, made_machine, manager
from opstend.workloads.backends import proxmox_vm
from opstend.workloads.models import Workload
from settings_jobs import client  # noqa: F401  (a fixture)

NAME = "vm-adminer"


class Api:
    """The Proxmox VE API of a server with one machine."""

    def __init__(self, *, notes: str, unfinished: bool = False, silent: bool = False) -> None:
        self.notes, self.unfinished, self.silent = notes, unfinished, silent

    async def get(self, path: str) -> Any:
        if self.silent:
            raise ConnectionError("no answer")
        if not path.endswith("/config"):
            return [{"vmid": 105, "name": NAME, "node": "h", "tags": "opstend-vm"}]
        start = {"cicustom": "user=x"} if self.unfinished else {}
        return {"description": self.notes, **start}


def interrupted(rt: Any, call: Any, *, state: str, vmid: int | None, after: int = 0) -> Job:
    """An application and the job the previous leader was installing it with."""
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="h", state=state)
    doc = w.model_dump(mode="json")
    if vmid:
        doc["guest"] = {"vmid": vmid, "server": "h", "host": "h"}
    rt.store.put("workload", "adminer", doc)
    steps = [Step(action="workload.deploy", params={"workload": "adminer"}, state="failed")]
    steps += [Step(action="workload.test", params={}, state="skipped")] * after
    job = Job(title="Deploy", category="deploy", target="workload/adminer", steps=steps,
              requested_by="ada", state=JobState.FAILED)  # fmt: skip
    call(rt.engine._save, job)
    return job


async def looked(rt: Any, job: Job) -> None:
    await made_machine.look(rt, job)
    await asyncio.gather(*made_machine._running.values())


def judged(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    api: Any,
    *,
    ok: bool = True,
    **how: Any,
) -> Job:
    rt = client.rt  # type: ignore[attr-defined]
    portal = client.portal
    assert portal is not None
    job = interrupted(rt, portal.call, **{"state": "running", "vmid": 105, **how})
    if api is not None:
        api.notes = api.notes.replace("$JOB", job.id)
    monkeypatch.setattr(rt, "proxmox_adapter_for", lambda _host: api)
    monkeypatch.setattr(rt, "machines", {"h": SimpleNamespace(runner=None)})

    async def checks(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": "web", "ok": ok}]

    monkeypatch.setattr(manager, "smoke_tests", checks)
    portal.call(looked, rt, job)
    return rt.engine.get(job.id)  # type: ignore[no-any-return]


def test_the_job_counts_as_finished_where_its_own_machine_runs_the_application(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    job = judged(client, monkeypatch, Api(notes="A VM.\nJob: $JOB"))
    assert job.state == JobState.SUCCEEDED and job.steps[0].state == StepState.DONE
    assert "was replaced" in job.message and "105" in job.message
    said = [e["action"] for e in client.rt.audit.entries(job_id=job.id)]  # type: ignore[attr-defined]
    assert "job.found_finished" in said


@pytest.mark.parametrize(
    ("api", "how", "says"),
    [
        (Api(notes="Job: $JOB"), {"ok": False}, "did not finish"),
        (Api(notes="Job: $JOB"), {"vmid": 106}, "not recorded with it"),
        (Api(notes="Job: $JOB"), {"after": 1}, "did not finish"),
        (Api(notes="Job: $JOB", unfinished=True), {"vmid": None, "state": "draft"},
         "begun and never finished"),
        (Api(notes="", silent=True), {}, "did not answer"),
        (None, {}, "did not answer"),
    ],
)  # fmt: skip
def test_what_is_not_certain_leaves_the_job_failed_with_a_sentence(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    api: Api | None, how: dict[str, Any], says: str,
) -> None:  # fmt: skip
    if api is not None:
        api = Api(notes=api.notes, unfinished=api.unfinished, silent=api.silent)
    job = judged(client, monkeypatch, api, **how)
    assert job.state == JobState.FAILED and says in job.message
    assert all(s.state != StepState.DONE for s in job.steps)


@pytest.mark.parametrize("notes", ["A VM.", "A VM.\nJob: somebody-else"])
def test_a_machine_of_the_name_that_this_job_did_not_make_says_nothing(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    notes: str,
) -> None:
    job = judged(client, monkeypatch, Api(notes=notes))
    assert job.state == JobState.FAILED and job.message == ""


def test_discarding_with_an_unfinished_machine_is_a_job_for_a_person(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = client.rt  # type: ignore[attr-defined]
    doc = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="h")
    rt.store.put("workload", "adminer", doc.model_dump(mode="json"))
    rt.store.put("host", "h", {"id": "h", "name": "pve1", "address": "192.0.2.2"})

    async def one(*_a: Any) -> int:
        return 105

    monkeypatch.setattr(declined, "unfinished_machine", one)
    r = client.post("/api/workloads/adminer/discard")
    assert r.status_code == 200, r.text
    assert r.json()["discarded"] is False
    job = rt.engine.get(r.json()["job"])
    assert job.state == "awaiting_approval"
    for part in (NAME, "105", "pve1", "Adminer"):
        assert part in job.title
    assert rt.store.get("workload", "adminer") is not None
    # Rejected, the draft stays as it was.
    assert client.post(f"/api/jobs/{job.id}/reject", json={}).status_code == 200
    assert rt.store.get("workload", "adminer") is not None


@pytest.mark.parametrize(("found", "note"), [(0, False), (None, True)])
def test_discarding_says_when_the_server_could_not_be_asked(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    found: int | None, note: bool,
) -> None:  # fmt: skip
    rt = client.rt  # type: ignore[attr-defined]
    doc = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="h")
    rt.store.put("workload", "adminer", doc.model_dump(mode="json"))

    async def look(*_a: Any) -> int | None:
        return found

    monkeypatch.setattr(declined, "unfinished_machine", look)
    r = client.post("/api/workloads/adminer/discard")
    assert r.status_code == 200 and r.json()["discarded"] is True, r.text
    assert rt.store.get("workload", "adminer") is None
    assert note is (NAME in r.json().get("note", ""))


@pytest.mark.parametrize(
    ("answer", "discarded", "says"),
    [
        (None, True, ""),
        ("VM 105 is not an unfinished VM of vm-adminer: not removed", False, "nothing was"),
    ],
)
def test_the_machine_is_looked_at_again_right_before_it_is_deleted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    answer: str | None, discarded: bool, says: str,
) -> None:  # fmt: skip
    rt = client.rt  # type: ignore[attr-defined]
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="h")
    rt.store.put("workload", "adminer", w.model_dump(mode="json"))
    rt.store.put("node", "n", {"id": "n", "host_id": "h"})
    asked: list[dict[str, Any]] = []

    async def on_server(_self: Any, _server: str, request: dict[str, Any], _t: float) -> Any:
        asked.append(request)
        if answer:
            raise guests.JobError(f"The Proxmox VE server n refused: {answer}")
        return {"vmid": 105, "removed": True}

    monkeypatch.setattr(guests.proxmox_vm.RuntimeFleet, "on_server", on_server)
    portal = client.portal
    assert portal is not None
    if says:
        with pytest.raises(guests.JobError, match=says):
            portal.call(guests.discard_machine, rt, w, 105)
    else:
        portal.call(guests.discard_machine, rt, w, 105)
    assert asked == [
        {"action": "remove_unfinished", "vmid": 105, "name": NAME, "app": "adminer", "fleet": ""}
    ]
    assert (rt.store.get("workload", "adminer") is None) == discarded


def test_an_application_installed_meanwhile_is_not_touched(
    client: TestClient,  # noqa: F811
) -> None:
    rt = client.rt  # type: ignore[attr-defined]
    w = Workload(id="adminer", name="Adminer", runtime="proxmox-vm", host_id="h", state="running")
    rt.store.put("workload", "adminer", w.model_dump(mode="json"))
    portal = client.portal
    assert portal is not None
    with pytest.raises(guests.JobError, match="Nothing was deleted"):
        portal.call(guests.discard_machine, rt, w, 105)


def test_a_server_that_answers_later_is_still_asked(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api = Api(notes="Job: $JOB", silent=True)
    job = judged(client, monkeypatch, api)
    rt = client.rt  # type: ignore[attr-defined]
    assert "did not answer" in job.message and rt.store.get(made_machine.KIND, job.id)
    api.silent = False
    monkeypatch.setattr(made_machine, "AGAIN", 0.0)
    portal = client.portal
    assert portal is not None

    async def again() -> None:  # what a round of the leader, the same or a later one, does
        made_machine.resume(rt)
        await asyncio.gather(*made_machine._running.values())

    portal.call(again)
    assert rt.engine.get(job.id).state == JobState.SUCCEEDED
    assert rt.store.get(made_machine.KIND, job.id) is None


@pytest.mark.parametrize("then", ["a later job", "discarded", "the job is gone", "an hour"])
def test_a_late_answer_changes_nothing_that_moved_on(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    then: str,
) -> None:
    api = Api(notes="Job: $JOB", silent=True)
    job = judged(client, monkeypatch, api)
    rt = client.rt  # type: ignore[attr-defined]
    portal = client.portal
    assert portal is not None
    api.silent = then == "an hour"
    monkeypatch.setattr(made_machine, "AGAIN", 0.0)
    if then == "a later job":
        later = job.model_copy(
            update={"id": "later", "created_at": job.created_at.replace(year=2999)}
        )
        portal.call(rt.engine._save, later)
    elif then == "discarded":
        rt.store.delete("workload", "adminer")
    elif then == "the job is gone":
        rt.store.delete("job", job.id)
    else:
        monkeypatch.setattr(made_machine, "GIVE_UP", 0.0)
    before = rt.store.get("workload", "adminer")

    async def again() -> None:
        made_machine.resume(rt)
        await asyncio.gather(*made_machine._running.values())

    portal.call(again)
    assert rt.store.get(made_machine.KIND, job.id) is None
    assert rt.store.get("workload", "adminer") == before
    if then != "the job is gone":
        now = rt.engine.get(job.id)
        assert now.state == JobState.FAILED
        assert ("is unknown" in now.message) == (then == "an hour")


# --- libvirt: the same questions, asked of the server's own command --------------------


def libvirt_server(rt: Any, monkeypatch: pytest.MonkeyPatch, answer: dict[str, Any] | None) -> list:
    """The command `opstend libvirt-vm` on the server of host `h`; None: it does not answer."""
    asked: list[dict[str, Any]] = []

    async def on_server(_self: Any, _server: str, request: dict[str, Any], _t: float) -> Any:
        asked.append(request)
        if answer is None:
            raise JobError("no answer")
        return answer

    monkeypatch.setattr(proxmox_vm.RuntimeFleet, "on_server", on_server)
    monkeypatch.setattr(lost, "fleet_id", lambda _rt: "AB:CD")
    rt.store.put("node", "srv", {"id": "srv", "name": "srv", "host_id": "h"})
    return asked


def there(job: str, **other: Any) -> dict[str, Any]:
    return {
        "exists": True, "ours": True, "app": "adminer", "fleet": "AB:CD", "job": job,
        "mac": "52:54:00:aa:bb:cc", "unfinished": True, "at": 1_800_000_000,
        "disk_gb": 6, "data_gb": 8, **other,
    }  # fmt: skip


def libvirt_judged(
    client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    *,
    guest: str = "",
) -> Job:
    rt = client.rt  # type: ignore[attr-defined]
    portal = client.portal
    assert portal is not None
    state = "running" if guest else "draft"
    job = interrupted(rt, portal.call, state=state, vmid=None)
    doc = {**rt.store.get("workload", "adminer"), "runtime": "libvirt-vm"}
    if guest:
        doc["guest"] = {"mac": guest, "server": "srv", "host": "h"}
    rt.store.put("workload", "adminer", doc)
    libvirt_server(rt, monkeypatch, None if answer is None else answer(job.id))
    monkeypatch.setattr(rt, "machines", {"h": SimpleNamespace(runner=None)})

    async def checks(*_a: Any, **_k: Any) -> list[dict[str, Any]]:
        return [{"name": "web", "ok": True}]

    monkeypatch.setattr(manager, "smoke_tests", checks)
    portal.call(looked, rt, job)
    return rt.engine.get(job.id)  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    ("answer", "says"),
    [
        (lambda job: there(job), "begun and never finished"),
        (lambda job: there(job, unfinished=False), "not recorded with it"),
        (None, "did not answer"),
        (lambda _job: there("somebody-else"), ""),
        (lambda job: there(job, fleet="EE:FF"), ""),
        (lambda _job: {"exists": False}, ""),
    ],
)  # fmt: skip
def test_a_libvirt_machine_of_a_cut_off_job_is_named(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, answer: Any, says: str,  # noqa: F811
) -> None:  # fmt: skip
    job = libvirt_judged(client, monkeypatch, answer)
    assert job.state == JobState.FAILED
    assert says in job.message if says else job.message == ""
    assert "number" not in job.message


def test_a_finished_libvirt_installation_does_not_end_as_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    job = libvirt_judged(
        client, monkeypatch, lambda job: there(job, unfinished=False), guest="52:54:00:aa:bb:cc"
    )
    assert job.state == JobState.SUCCEEDED and "checks pass" in job.message


def test_discarding_deletes_exactly_the_libvirt_machine_that_was_shown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    rt = client.rt  # type: ignore[attr-defined]
    doc = Workload(id="adminer", name="Adminer", runtime="libvirt-vm", host_id="h")
    rt.store.put("workload", "adminer", doc.model_dump(mode="json"))
    rt.store.put("host", "h", {"id": "h", "name": "box1", "address": "192.0.2.2"})
    asked = libvirt_server(rt, monkeypatch, there("j1"))
    r = client.post("/api/workloads/adminer/discard")
    assert r.status_code == 200 and r.json()["discarded"] is False, r.text
    job = rt.engine.get(r.json()["job"])
    for said in ("vm-adminer", "srv", "6 GB, 8 GB", "2027-01-15 08:00 UTC"):
        assert said in job.title, job.title
    assert job.steps[0].params["vmid"] == "52:54:00:aa:bb:cc"
    asked.clear()
    assert client.portal is not None
    client.portal.call(guests.discard_machine, rt, doc, job.steps[0].params["vmid"])
    assert asked == [{
        "action": "remove_unfinished", "name": "vm-adminer", "mac": "52:54:00:aa:bb:cc",
        "app": "adminer", "fleet": "AB:CD",
    }]  # fmt: skip
    assert rt.store.get("workload", "adminer") is None


def test_a_libvirt_server_that_does_not_answer_is_not_taken_for_empty(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    rt = client.rt  # type: ignore[attr-defined]
    doc = Workload(id="adminer", name="Adminer", runtime="libvirt-vm", host_id="h")
    libvirt_server(rt, monkeypatch, None)
    assert client.portal is not None
    mine = doc.model_dump(mode="json")
    assert client.portal.call(declined.machines, rt, mine, "h") is None
    assert client.portal.call(declined.machine_gone, rt, mine) is False
