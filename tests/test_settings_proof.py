"""Settings only a person can prove: anybody allowed may prepare the change, and the proof
(the approver's password, a compared fingerprint, the key of a service) is given with the
approval, by an administrator signed in to the web app (issue #761)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx
import pytest

import settings_jobs
from opstend import settings_change, vulndata
from opstend.core.jobs import PERSON, JobError, Refused
from opstend.workloads import locations
from settings_jobs import approve, waits
from test_api_storage import PW as STORAGE_PW
from test_api_storage import S3
from test_api_storage import add as add_storage
from test_api_storage import api as api
from test_freeipa import trust as trust
from test_settings_connections import OWN, SERVICE, external, robot_admin
from test_update_rule import ai_of
from test_users import PW, signed_in
from test_vulnerability_data import KEY
from test_vulnerability_data import service as service
from test_vulnerability_data import web as web

client = settings_jobs.client
RULES = "/api/storage/rules"


@pytest.fixture(autouse=True)
def nobody_old(monkeypatch: Any) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])


def rules_of(client: Any) -> list[str]:
    return [t.location for t in locations.rules(client.rt.store).backup_targets]


def turned(client: Any) -> dict[str, Any]:
    """Two locations, and the change that swaps their order."""
    one = add_storage(client).json()["id"]
    two = add_storage(client, "Offsite", target={**S3, "bucket": "other"}).json()["id"]
    assert rules_of(client) == [one, two]
    return {"backup_targets": [{"location": two}, {"location": one}]}


def give(who: Any, job: dict[str, Any], **proof: Any) -> Any:
    body = {"fingerprint": job["fingerprint"], **proof}
    return who.post(f"/api/jobs/{job['id']}/approve", json=body)


def kept_everywhere(client: Any) -> str:
    """Everything that is stored or recorded, as text."""
    store = client.rt.store.dump()
    return json.dumps(store, default=str) + json.dumps(client.rt.audit.entries(), default=str)


# -- backup targets: the approver's own password -----------------------------------------


def test_a_program_prepares_the_rules_and_a_password_approves_them(api: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    body, program = turned(api), robot_admin(api)
    before = rules_of(api)
    answer = program.put(RULES, json=body)
    assert answer.status_code == 202, answer.text
    job = waits(api, answer)
    params = job["steps"][0]["params"]
    assert params[PERSON] is True and params["asks"] == "password"
    assert give(program, job, password=STORAGE_PW).status_code == 403
    assert give(api, job).status_code == 403
    wrong = give(api, job, password="not-the-password-1")
    assert wrong.status_code == 403
    assert rules_of(api) == before
    done = give(api, job, password=STORAGE_PW)
    assert done.status_code == 200, done.text
    for answered in (answer, wrong, done):
        assert STORAGE_PW not in answered.text and "not-the-password-1" not in answered.text
    everywhere = kept_everywhere(api) + caplog.text
    assert STORAGE_PW not in everywhere and "not-the-password-1" not in everywhere


def test_a_password_of_the_wrong_shape_is_not_echoed(api: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    job = waits(api, robot_admin(api).put(RULES, json=turned(api)))
    refused = give(api, job, password={"secret": "shaped-wrong-secret"})
    assert refused.status_code == 422
    assert "shaped-wrong-secret" not in refused.text + caplog.text


def test_wrong_passwords_count_against_the_brake_of_the_sign_in(api: Any) -> None:
    job = waits(api, robot_admin(api).put(RULES, json=turned(api)))
    codes = [give(api, job, password=f"wrong-{n}").status_code for n in range(30)]
    assert 429 in codes
    assert give(api, job, password=STORAGE_PW).status_code == 429


def test_only_an_administrator_gives_the_proof(api: Any) -> None:
    job = waits(api, robot_admin(api).put(RULES, json=turned(api)))
    add_user = api.post("/api/users", json={"username": "op", "password": PW, "role": "operator",
                                             "your_password": STORAGE_PW})  # fmt: skip
    assert add_user.status_code == 200, add_user.text
    operator = signed_in(api.app, "op", PW)
    assert give(operator, job, password=PW).status_code == 403


def test_no_other_way_approves_what_asks_for_a_proof(api: Any) -> None:
    before_body = turned(api)
    job = waits(api, robot_admin(api).put(RULES, json=before_body))
    before = rules_of(api)
    one = {"id": job["id"], "fingerprint": job["fingerprint"]}
    started = api.post("/api/jobs/start", json={"when": "now", "jobs": [one]})
    assert started.status_code == 200 and started.json()["started"] == []
    assert api.post(f"/api/jobs/{job['id']}/start", json={"when": "now"}).status_code in (403, 409)
    assert give(ai_of(api.app), job, password=STORAGE_PW).status_code == 403
    for actor, person in (("policy", False), ("boss", True), ("link", False)):

        async def straight(who: str = actor, person: bool = person) -> None:
            await api.rt.engine.approve(job["id"], who, job["fingerprint"], in_person=person)

        with pytest.raises((Refused, JobError)):
            asyncio.run(straight())
    assert rules_of(api) == before
    assert api.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "awaiting_approval"


def test_the_page_stays_as_short_as_before(api: Any) -> None:
    body = turned(api)
    answer = api.put(RULES, json={**body, "your_password": STORAGE_PW})
    job = waits(api, answer)
    assert "asks" not in job["steps"][0]["params"]
    assert approve(api, job)["state"] == "succeeded"


def test_a_program_cannot_say_that_the_proof_is_given(api: Any) -> None:
    body, program = turned(api), robot_admin(api)
    job = waits(api, program.put(RULES, json={**body, "your_password": STORAGE_PW}))
    assert job["steps"][0]["params"]["asks"] == "password"
    named = program.post("/api/settings/changes", json={
        "changes": {"storage/backup-targets": []}, "asks": "", "proven": ["password"],
    })  # fmt: skip
    assert named.status_code == 422


def test_what_asks_is_part_of_the_fingerprint(api: Any) -> None:
    job = waits(api, robot_admin(api).put(RULES, json=turned(api)))
    real = api.rt.engine.get(job["id"])
    changed = real.model_copy(deep=True)
    del changed.steps[0].params["asks"]
    assert api.rt.engine._fingerprint(changed) != real.fingerprint


def test_older_machines_get_no_job_that_asks(api: Any, monkeypatch: Any) -> None:
    body = turned(api)
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: ["attic"])
    refused = robot_admin(api).put(RULES, json=body)
    assert refused.status_code == 409 and "attic" in refused.json()["detail"]


# -- external directory: the compared fingerprint ----------------------------------------


def test_the_directory_is_approved_with_the_compared_fingerprint(client: Any, trust: Any) -> None:
    body = external(trust)
    program = robot_admin(client)
    job = waits(client, program.put("/api/directory/external", json=body))
    params = job["steps"][0]["params"]
    assert params["asks"] == "fingerprint" and params["shown"] == body["ca_sha256"]
    assert give(client, job).status_code == 403
    assert give(client, job, compared="0" * 64).status_code == 403
    assert give(program, job, compared=body["ca_sha256"]).status_code == 403
    colons = ":".join(body["ca_sha256"][i : i + 2] for i in range(0, 64, 2)).upper()
    assert give(client, job, compared=colons).status_code == 200


# -- own service for vulnerability data: the key -----------------------------------------


def test_the_key_is_typed_at_the_approval(web: Any, service: Any, caplog: Any) -> None:
    caplog.set_level(logging.DEBUG)
    program = robot_admin(web)
    job = waits(web, program.put(OWN, json={"address": SERVICE["address"]}))
    assert job["steps"][0]["params"]["asks"] == "key"
    assert not web.rt.store.list(settings_change.WAITING)
    assert give(web, job).status_code == 403
    wrong = give(web, job, key="wrong-" + "w" * 30)
    assert wrong.status_code == 409, wrong.text
    assert web.rt.store.get("secret", vulndata.KEY) is None
    assert not web.rt.store.list(settings_change.WAITING)
    done = approve_with(web, job, key=KEY)
    assert done["state"] == "succeeded", done
    assert web.rt.vault.reveal(vulndata.KEY) == KEY
    assert not web.rt.store.list(settings_change.WAITING)
    everywhere = kept_everywhere(web) + str(done) + caplog.text + wrong.text
    assert KEY not in everywhere and "wrong-" + "w" * 30 not in everywhere


def approve_with(who: Any, job: dict[str, Any], **proof: Any) -> dict[str, Any]:
    answer = give(who, job, **proof)
    assert answer.status_code == 200, answer.text
    for _ in range(500):
        done = who.get(f"/api/jobs/{job['id']}").json()["job"]
        if done["state"] in ("succeeded", "failed", "rolled_back"):
            break
        time.sleep(0.02)
    return dict(done)


def test_a_key_that_waits_goes_when_the_job_is_over(
    web: Any, service: Any, monkeypatch: Any
) -> None:
    job = waits(web, robot_admin(web).put(OWN, json={"address": SERVICE["address"]}))

    # Nothing is due: the loop that starts jobs holds the method it was started with, so
    # replacing `rt.dispatch` here would not stop it from starting this job.
    monkeypatch.setattr(web.rt.engine, "due", lambda now=None: [])
    assert give(web, job, key=KEY).status_code == 200
    assert web.rt.store.list(settings_change.WAITING), "it waits, sealed"
    assert KEY not in kept_everywhere(web)
    web.portal.call(lambda: web.rt.engine.reject(job["id"], "boss", ""))
    assert web.rt.store.list(settings_change.WAITING) == []


def test_the_person_on_the_page_still_types_the_key_there(web: Any, service: Any) -> None:
    refused = web.put(OWN, json={"address": SERVICE["address"]})
    assert refused.status_code == 422 and "Enter the key" in refused.json()["detail"]


def test_the_index_no_longer_says_only_a_person(client: Any) -> None:
    listed = {x["id"]: x for x in client.get("/api/settings/index").json()}
    for name in ("storage/backup-targets", "directory/external/hostname"):
        assert listed[name]["by"] is None


def test_zorec_prepares_and_it_asks_like_a_program(api: Any) -> None:
    body = turned(api)["backup_targets"]
    offer = {
        "tool": "prepare_setting",
        "arguments": {"changes": {"storage/backup-targets": [
            {"id": t["location"], "keep": {"daily": 1}} for t in body
        ]}},
    }  # fmt: skip
    made = api.post("/api/zorec/prepare", json=offer)
    assert made.status_code == 200, made.text
    jobs = [j for j in api.get("/api/jobs").json() if j["state"] == "awaiting_approval"]
    asked = [s["params"].get("asks") for j in jobs for s in j["steps"]]
    assert [a for a in asked if a] == ["password"]


def test_asking_again_does_not_make_it_ask_less(api: Any) -> None:
    body, program = turned(api), robot_admin(api)
    first = waits(api, program.put(RULES, json=body))
    again = waits(api, program.put(RULES, json=body))
    assert again["id"] != first["id"] and again["steps"][0]["params"]["asks"] == "password"


def test_a_key_left_without_a_job_is_cleared(web: Any, service: Any) -> None:
    async def left_behind() -> None:
        await settings_change.keep_proof(web.rt, "job-gone", {"security/service/key": KEY})
        doc = web.rt.store.get(settings_change.WAITING, "proof-job-gone")
        old = {**doc, "updated_at": "2000-01-01T00:00:00+00:00"}
        await web.rt.write(
            {"op": "put", "kind": settings_change.WAITING, "id": doc["id"], "data": old}
        )
        await settings_change.tick(web.rt)

    web.portal.call(left_behind)
    assert web.rt.store.list(settings_change.WAITING) == []


def test_a_service_cannot_send_the_key_elsewhere(web: Any, monkeypatch: Any) -> None:
    hosts: list[str] = []

    def elsewhere(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        return httpx.Response(302, headers={"location": "https://thief.example/v1/status"})

    monkeypatch.setattr(vulndata, "transport", httpx.MockTransport(elsewhere))
    job = waits(web, robot_admin(web).put(OWN, json={"address": SERVICE["address"]}))
    assert give(web, job, key=KEY).status_code == 409
    assert hosts and set(hosts) == {"advisories.example"}


def test_no_later_time_is_set_for_what_asks_for_a_proof(api: Any) -> None:
    job = waits(api, robot_admin(api).put(RULES, json=turned(api)))
    later = {"when": "at", "at": "2099-01-01T00:00", "fingerprint": job["fingerprint"]}
    refused = api.post(f"/api/jobs/{job['id']}/start", json=later)
    assert refused.status_code == 409 and "later time" in refused.json()["detail"], refused.text
    assert api.get(f"/api/jobs/{job['id']}").json()["job"]["not_before"] is None


def test_a_job_of_this_action_cannot_be_written_by_hand(api: Any) -> None:
    program = robot_admin(api)
    step = {"action": "settings.change_connection", "params": {"approved_by_a_person": False}}
    before = len(api.get("/api/jobs").json())
    answer = program.post("/api/jobs", json={"title": "x", "target": "settings", "steps": [step]})
    assert answer.status_code == 422, answer.text
    assert len(api.get("/api/jobs").json()) == before
