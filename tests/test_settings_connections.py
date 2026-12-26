"""Where OpsTend looks and what it connects to, as settings: catalog sources, build hosts,
the own service for vulnerability data, backup targets, the external Directory and who may
be a controller. Each earlier call prepares a job, and after its approval leaves what the
call left before."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

import settings_jobs
from opstend import directory, settings_change, vulndata
from opstend.adapters import freeipa
from opstend.ai_tools import bridge
from opstend.api.auth import Role, Session
from opstend.builder import published
from opstend.core.jobs import PERSON
from opstend.security import fleet
from opstend.workloads import locations, pending
from opstend.workloads.catalog import Adapter
from settings_jobs import approve, index, saved, waits
from test_access_matrix import accounts as accounts
from test_api_storage import PW as STORAGE_PW
from test_api_storage import S3
from test_api_storage import add as add_storage
from test_api_storage import api as api
from test_freeipa import trust as trust
from test_image_build import OTHER, source_adapter
from test_update_rule import ai_of
from test_users import ADMIN_PW, PW, add, signed_in
from test_vulnerability_data import KEY
from test_vulnerability_data import service as service
from test_vulnerability_data import web as web

client = settings_jobs.client
SOURCES, TOKEN = "/api/catalog/sources", "ghp_" + "a1B2" * 9
OWN = "/api/vulnerability-data/external"
SERVICE = {"address": "https://advisories.example", "key": KEY, "ca_pem": ""}
ADDRESS = "security/service/address"
GITHUB = {"id": "gh", "kind": "github", "owner": "somebody"}


def ask(who: Any, changes: dict[str, Any], **secrets: str) -> Any:
    body = {"changes": changes, "secrets": {k.replace("__", "/"): v for k, v in secrets.items()}}
    return who.post("/api/settings/changes", json=body)


def robot_admin(client: Any) -> TestClient:
    """A program with an administrator's token."""
    made = client.post("/api/tokens", json={"name": "s", "role": "admin", "days": 1}).json()
    head = {"authorization": f"Bearer {made['token']}", "accept-language": "en"}
    return TestClient(client.app, headers=head)


def stored(client: Any) -> str:
    return json.dumps(client.rt.store.dump())


# -- catalog sources --------------------------------------------------------------------


def test_catalog_sources_wait_and_the_token_is_shown_nowhere(client: Any) -> None:
    before = client.get(SOURCES).json()["sources"]
    body = {"sources": [*before, GITHUB], "tokens": {"gh": TOKEN}}
    answer = client.put(SOURCES, json=body)
    job = waits(client, answer)
    assert answer.json()["sources"] == before == client.get(SOURCES).json()["sources"]
    assert answer.headers["content-location"] == SOURCES
    effect = job["steps"][0]["effect"]
    assert "gh is added" in effect and "a new value, not shown" in effect
    assert TOKEN not in answer.text + stored(client) + str(index(client))
    assert approve(client, job)["state"] == "succeeded"
    now = {x["id"]: x for x in client.get(SOURCES).json()["sources"]}
    assert now["gh"]["has_token"] and now["gh"]["owner"] == "somebody" and len(now) == 2
    assert client.rt.vault.reveal("catalog-source-gh") == TOKEN
    assert TOKEN not in stored(client) + json.dumps(client.rt.audit.entries())
    # What the page read goes back as it is, and changes nothing.
    again = client.put(SOURCES, json={"sources": list(now.values())})
    assert again.status_code == 200 and again.json()["sources"] == list(now.values())
    # Another kind of source does not keep the token of the one before it.
    hub = {"id": "gh", "kind": "docker-hub", "owner": "somebody"}
    saved(client, client.put(SOURCES, json={"sources": [*before, hub]}))
    assert client.rt.store.get("secret", "catalog-source-gh") is None


def test_catalog_sources_refuse_what_they_refused(client: Any) -> None:
    put = lambda **b: client.put(SOURCES, json={"sources": [GITHUB], **b})  # noqa: E731
    assert put(tokens={"x": TOKEN}).status_code == 422
    assert put(clear_tokens=["x"]).status_code == 422
    assert put(tokens={"gh": "no token"}).status_code == 422
    hub = {"id": "hub", "kind": "docker-hub", "owner": "somebody"}
    assert put(sources=[hub], tokens={"hub": TOKEN}).status_code == 422
    twice = put(sources=[GITHUB, GITHUB])
    assert twice.status_code == 422 and "own id" in twice.json()["detail"]
    assert put(sources=[{"id": "a", "kind": "registry"}]).status_code == 422


def test_zorec_prepares_a_source_and_a_person_adds_its_token(client: Any) -> None:
    robot = ai_of(client.app)
    now = index(client)["catalog/sources"]["value"]
    body = {"changes": {"catalog/sources": [*now, GITHUB]}}
    assert robot.post("/api/settings/changes/check", json=body).status_code == 200
    program = robot_admin(client)
    made = program.post("/api/settings/changes", json=body)
    assert made.status_code == 200, made.text
    assert approve(client, made.json())["state"] == "succeeded"
    token = {"secrets": {"catalog/tokens/gh": TOKEN}}
    assert program.post("/api/settings/changes", json=token).status_code == 403
    assert index(client)["catalog/tokens/gh"]["set"] is False
    assert ask(client, {}, catalog__tokens__gh="short").status_code == 422
    approve(client, ask(client, {}, catalog__tokens__gh=TOKEN).json())
    assert client.rt.vault.reveal("catalog-source-gh") == TOKEN
    assert index(client)["catalog/tokens/gh"]["set"] is True
    # Both at once, for a source that is not there yet.
    other = {**GITHUB, "id": "two"}
    both = ask(client, {"catalog/sources": [*now, GITHUB, other]}, catalog__tokens__two=TOKEN)
    assert approve(client, both.json())["state"] == "succeeded"
    assert [s.secret_id for s in published.load(client.rt.store).sources[1:]] == [
        "catalog-source-gh",
        "catalog-source-two",
    ]


# -- build hosts ------------------------------------------------------------------------


def test_build_hosts_of_the_approved_and_of_the_waiting_version(client: Any) -> None:
    store, path = client.rt.store, "/api/catalog/notes/build-hosts"
    assert client.put(path, json={"hosts": []}).status_code == 404
    data = source_adapter() | {"status": "approved"}
    store.put("adapter", "notes", Adapter.model_validate(data).model_dump(mode="json"))
    data = source_adapter(commit=OTHER) | {"version": "1.1.0", "status": "draft"}
    store.put(pending.KIND, "notes", Adapter.model_validate(data).model_dump(mode="json"))
    assert client.put(path, json={"hosts": ["bad host"]}).status_code == 422
    answer = client.put(path + "?pending_version=true", json={"hosts": ["pypi.org", "github.com"]})
    assert answer.json()["egress_hosts"] == ["pypi.org"], "the old form, with what still holds"
    assert "content-location" not in answer.headers, "the path cannot be read"
    done = saved(client, answer)
    assert "pypi.org → pypi.org, github.com" in done["steps"][0]["effect"]
    hosts = lambda kind: store.get(kind, "notes")["build"]["egress_hosts"]  # noqa: E731
    assert (hosts("adapter"), hosts(pending.KIND)) == (["pypi.org"], ["pypi.org", "github.com"])
    listed = index(client)
    assert listed["catalog/build-hosts/notes"]["value"] == ["pypi.org"]
    key = "catalog/build-hosts/notes/next"
    assert listed[key]["value"] == ["pypi.org", "github.com"]
    # The version was taken or dropped before the approval: nothing is written.
    job = ask(client, {key: ["pypi.org"]}).json()
    store.delete(pending.KIND, "notes")
    body = {"fingerprint": job["fingerprint"]}
    assert client.post(f"/api/jobs/{job['id']}/approve", json=body).status_code == 409


# -- the own service for vulnerability data ---------------------------------------------


def test_an_own_service_is_tested_waits_and_is_used_after_the_approval(
    web: Any, service: Any
) -> None:
    refused = web.put(OWN, json={**SERVICE, "key": "wrong"})
    assert refused.status_code == 422 and not web.rt.store.list(settings_change.WAITING)
    answer = web.put(OWN, json=SERVICE)
    assert answer.json()["provider"] == "none" and answer.json()["tested"]["ok"]
    assert "content-location" not in answer.headers, "the page reads `tested` of this answer"
    assert KEY not in answer.text + stored(web)
    done = saved(web, answer)
    assert KEY not in str(done) + stored(web)
    now = web.get("/api/vulnerability-data").json()
    assert now["provider"] == "external" and now["has_key"]
    assert web.rt.vault.reveal(vulndata.KEY) == KEY
    assert json.loads(web.rt.store.meta(fleet.REQUEST) or "{}")["by"] == "system"
    # Nothing to change: tested all the same, no job.
    same = web.put(OWN, json={"address": SERVICE["address"]})
    assert same.status_code == 200 and same.json()["tested"]["ok"]
    # Its stored key goes to no other address, whoever asks.
    seen = len(service.requests)
    moved = ask(web, {ADDRESS: "https://other.example"})
    assert moved.status_code == 422 and "Enter the key" in moved.json()["detail"]
    assert len(service.requests) == seen
    gone = web.delete(OWN)
    assert gone.json()["provider"] == "external", "it holds until the approval"
    saved(web, gone)
    after = web.get("/api/vulnerability-data").json()
    assert after["provider"] == "none" and after["chosen"] and not after["has_key"]
    assert web.rt.store.get("secret", vulndata.KEY) is None
    assert web.delete(OWN).status_code == 409


def test_an_own_service_that_stopped_answering_is_not_saved(web: Any, monkeypatch: Any) -> None:
    job = waits(web, web.put(OWN, json=SERVICE))

    async def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": False, "problem": "The service does not answer."}

    monkeypatch.setattr(vulndata, "test", down)
    done = approve(web, job)
    assert done["state"] == "failed" and "does not answer" in str(done)
    assert done["message"] == "A step failed. Nothing was changed."
    assert web.get("/api/vulnerability-data").json()["provider"] == "none"
    assert web.rt.store.get("secret", vulndata.KEY) is None
    assert web.rt.store.list(settings_change.WAITING) == []


def test_another_key_that_could_not_be_tried_leaves_the_one_in_use(
    web: Any, monkeypatch: Any
) -> None:
    saved(web, web.put(OWN, json=SERVICE))
    before = web.rt.store.get("secret", vulndata.KEY)
    answers = vulndata.test

    async def fine(*_a: Any, **_k: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(vulndata, "test", fine)
    job = waits(web, web.put(OWN, json={**SERVICE, "key": "k" * 30}))
    monkeypatch.setattr(vulndata, "test", answers)  # the service does not know that key
    done = approve(web, job)
    assert (done["state"], done["message"]) == ("failed", "A step failed. Nothing was changed.")
    now = web.get("/api/vulnerability-data").json()
    assert (now["provider"], now["address"]) == ("external", SERVICE["address"])
    assert web.rt.store.get("secret", vulndata.KEY) == before
    assert web.rt.vault.reveal(vulndata.KEY) == KEY


def test_the_way_back_to_another_address_takes_no_key_along(
    web: Any, service: Any, monkeypatch: Any
) -> None:
    """The key typed for the new address must not go to the one before it; that one's own
    key is not known any more, and the job says that something stays to be done."""
    saved(web, web.put(OWN, json=SERVICE))
    service.key = None  # takes any key, and notes it
    other = {"address": "https://other.example", "key": "of-the-other-" + "k" * 20}
    job = waits(web, web.put(OWN, json={**other, "ca_pem": ""}))

    async def unconfirmed(*_a: Any) -> bool:
        return False

    monkeypatch.setattr(settings_change._Change, "verify", unconfirmed)
    done = approve(web, job)
    assert done["state"] == "failed" and "stays in place" in done["message"], done
    now = web.get("/api/vulnerability-data").json()
    assert (now["provider"], now["address"]) == ("external", SERVICE["address"])
    service.keys_seen.clear()
    found = vulndata.client(web.rt)  # as the scan asks it
    assert found is not None and found.address == SERVICE["address"]
    web.portal.call(found.check)
    assert service.keys_seen, "it was asked something that takes a key"
    assert not any(other["key"] in x or KEY in x for x in service.keys_seen), "no key was sent"
    assert not now["has_key"] and web.rt.store.get("secret", vulndata.KEY) is None


def test_a_program_still_sends_a_secret_and_approves_it_itself(web: Any, service: Any) -> None:
    """With an administrator's token both calls saved at once before."""
    program = robot_admin(web)
    sent = program.put(SOURCES, json={"sources": [GITHUB], "tokens": {"gh": TOKEN}})
    done = approve(program, waits(program, sent))
    assert done["state"] == "succeeded" and done["approved_by"].startswith("api:"), done
    assert web.rt.vault.reveal("catalog-source-gh") == TOKEN
    done = approve(program, waits(program, program.put(OWN, json=SERVICE)))
    assert done["state"] == "succeeded" and done["approved_by"].startswith("api:"), done
    assert web.rt.vault.reveal(vulndata.KEY) == KEY
    assert web.get("/api/vulnerability-data").json()["provider"] == "external"


def test_checking_a_change_asks_no_server(web: Any, service: Any) -> None:
    """Operators may check: it must not let them reach addresses through OpsTend."""
    saved(web, web.put(OWN, json=SERVICE))
    seen = len(service.requests)
    r = web.post("/api/settings/changes/check", json={"changes": {ADDRESS: ""}})
    assert r.status_code == 200 and len(service.requests) == seen


def test_the_service_opstend_runs_is_not_replaced(client: Any) -> None:
    assert client.put(OWN, json=SERVICE).status_code == 409
    assert ask(client, {ADDRESS: SERVICE["address"]}).status_code == 409


# -- only a person ----------------------------------------------------------------------


def test_backup_targets_need_the_password_and_wait(api: Any, monkeypatch: Any) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
    one = add_storage(api).json()["id"]
    two = add_storage(api, "Offsite", target={**S3, "bucket": "other"}).json()["id"]
    rules = lambda: [t.location for t in locations.rules(api.rt.store).backup_targets]  # noqa: E731
    assert rules() == [one, two]
    turned = {"backup_targets": [{"location": two, "keep": {"daily": 3}}, {"location": one}]}
    path = "/api/storage/rules"
    assert api.put(path, json={**turned, "your_password": "wrong"}).status_code == 403
    answer = api.put(path, json={**turned, "your_password": STORAGE_PW})
    job = waits(api, answer)
    assert answer.headers["content-location"] == "/api/storage"
    assert "Offsite changes" in job["steps"][0]["effect"] and rules() == [one, two]
    assert job["steps"][0]["params"][PERSON] is True and STORAGE_PW not in str(job)
    assert approve(api, job)["state"] == "succeeded"
    assert rules() == [two, one]
    assert locations.rules(api.rt.store).backup_targets[0].keep.daily == 3
    gone = {"backup_targets": [{"location": "nowhere"}], "your_password": STORAGE_PW}
    assert api.put(path, json=gone).status_code == 422
    # By the common way, which takes no password, the approval asks for it.
    other = ask(api, {"storage/backup-targets": []})
    assert other.status_code == 200 and other.json()["steps"][0]["params"]["asks"] == "password"


def external(trust: Any) -> dict[str, Any]:
    pem, config = trust
    return {"hostname": config.hostname, "address": str(config.address),
            "ca_pem": pem.decode(), "ca_sha256": config.ca_sha256}  # fmt: skip


def test_an_external_directory_is_checked_before_and_after_the_approval(
    client: Any, trust: Any, monkeypatch: Any
) -> None:
    path, body = "/api/directory/external", external(trust)
    before = client.get("/api/directory").json()["mode"]
    assert client.put(path, json={**body, "ca_sha256": "0" * 64}).status_code == 422
    assert client.put(path, json={**body, "address": "8.8.8.8"}).status_code == 422
    answer = client.put(path, json=body)
    job = waits(client, answer)
    assert answer.headers["content-location"] == "/api/directory"
    assert client.get("/api/directory").json()["mode"] == before != "own"
    step = job["steps"][0]
    assert step["params"][PERSON] is True and body["ca_sha256"] in step["effect"]
    assert "BEGIN CERTIFICATE" not in str(job) and body["address"] not in str(job)
    assert approve(client, job)["state"] == "succeeded"
    assert client.get("/api/directory").json()["mode"] == "own"
    kept = client.rt.store.get(directory.KIND, directory.SETTINGS)
    assert kept["connection"] == body and kept["verified"]["binding"][0] == body["hostname"]

    async def refused(_rt: Any, _connection: Any) -> dict[str, Any]:
        raise freeipa.Unavailable

    job = waits(client, client.put(path, json={**body, "hostname": "ipa02.fleet.test"}))
    monkeypatch.setattr(directory, "observed", refused)
    done = approve(client, job)
    assert done["state"] == "failed" and "could not be verified" in str(done)
    assert client.rt.store.get(directory.KIND, directory.SETTINGS)["connection"] == body
    # Asked and checked by the common way too: that FreeIPA does not answer.
    moved = ask(client, {"directory/external/hostname": "x.example"})
    assert moved.status_code == 422 and "could not be verified" in moved.json()["detail"]


def test_programs_prepare_what_only_a_person_proves(client: Any, trust: Any) -> None:
    program = robot_admin(client)
    job = waits(client, program.put("/api/directory/external", json=external(trust)))
    assert job["steps"][0]["params"]["asks"] == "fingerprint"
    listed = index(client)
    for key in ("storage/backup-targets", "directory/external/hostname"):
        assert listed[key]["by"] is None and listed[key]["page"]
    other = ask(client, {"directory/mode": "directory"})
    assert other.status_code == 422, "leaving an external Directory is not prepared here"


# -- controllers ------------------------------------------------------------------------


def member(client: Any) -> str:
    """A node that may be a controller now."""
    listed = index(client).items()
    return next(k.rpartition("/")[2] for k, x in listed
                if k.startswith("cluster/controllers/") and x["value"] is True)  # fmt: skip


def test_a_controller_is_chosen_by_a_job_that_says_what_follows(client: Any) -> None:
    node = member(client)
    path, key = f"/api/cluster/nodes/{node}/controller", f"cluster/controllers/{node}"
    view = client.get(path, params={"may": False}).json()
    answer = client.put(path, json={"may": False})
    job = waits(client, answer)
    assert {k: answer.json()[k] for k in view} == view, "the old form"
    # The path is read with the choice in question.
    assert client.get(answer.headers["content-location"]).json() == view
    assert all(w in job["steps"][0]["effect"] for w in view["warnings"])
    assert index(client)[key]["value"] is True
    assert approve(client, job)["state"] == "succeeded"
    assert client.rt.store.get("node", node)["labels"]["voter"] == "no"
    assert index(client)[key]["value"] is False


def test_zorec_and_programs_prepare_a_controller_and_only_a_person_approves(client: Any) -> None:
    node = member(client)
    body = {"changes": {f"cluster/controllers/{node}": False}}
    robot, program = ai_of(client.app), robot_admin(client)
    assert robot.post("/api/settings/changes/check", json=body).status_code == 200
    offer = {"tool": "prepare_setting", "arguments": body}
    mine = client.post("/api/zorec/prepare", json=offer)
    assert mine.status_code == 200, mine.text
    path = f"/api/cluster/nodes/{node}/controller"
    job = waits(client, program.put(path, json={"may": False}))
    assert job["steps"][0]["params"][PERSON] is True
    decide = {"fingerprint": job["fingerprint"]}
    admin_ai = Session("", "zorec", "Zorec", Role.ADMIN, "", 0, ai=True)
    for who in (program, robot, TestClient(bridge._As(client.app, admin_ai))):
        r = who.post(f"/api/jobs/{job['id']}/approve", json=decide)
        assert r.status_code == 403, r.text
    assert "voter" not in client.rt.store.get("node", node)["labels"]
    assert approve(client, job)["state"] == "succeeded"
    assert client.rt.store.get("node", node)["labels"]["voter"] == "no"


def test_what_stands_in_the_way_of_a_controller_is_said_again_at_the_approval(
    client: Any, monkeypatch: Any
) -> None:
    node = member(client)
    path = f"/api/cluster/nodes/{node}/controller"
    job = waits(client, client.put(path, json={"may": False}))
    monkeypatch.setattr(client.rt, "controller_choice", lambda *_a: ["Nobody could take over."])
    assert client.put(path, json={"may": False}).status_code == 409
    done = approve(client, job)
    assert done["state"] == "failed" and "take over" in str(done)
    assert client.put("/api/cluster/nodes/none/controller", json={"may": True}).status_code == 404


# -- all of them ------------------------------------------------------------------------


def test_only_administrators_change_and_approve_connections(
    accounts: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(settings_change, "old_nodes", lambda *_a, **_k: [])
    app, _ = accounts
    boss = signed_in(app, "boss", ADMIN_PW)
    add(boss, "helper", "operator")
    helper = signed_in(app, "helper", PW, "10.1.0.4")
    key, value = f"cluster/controllers/{member(boss)}", False
    assert ask(helper, {key: value}).status_code == 403
    job = ask(boss, {key: value}).json()
    body = {"fingerprint": job["fingerprint"]}
    assert helper.post(f"/api/jobs/{job['id']}/approve", json=body).status_code == 403


CHANGES: dict[str, dict[str, Any]] = {
    "sources": {"catalog/sources": [GITHUB]},
    "builds": {"catalog/build-hosts/notes": ["pypi.org", "github.com"]},
    "vulnerability": {ADDRESS: SERVICE["address"]},
    "controllers": {},  # the node is chosen in the test
}


@pytest.mark.parametrize("group", CHANGES)
def test_neither_the_policy_nor_zorec_nor_a_link_approves_a_connection(
    web: Any, service: Any, group: str
) -> None:
    """Even with every area on automatic. A program with an administrator's token could make
    these changes at once before, so it may approve them; for a controller it may not."""
    saved(web, web.post("/api/policy/preset", json={"preset": "full"}))
    adapter = Adapter.model_validate(source_adapter() | {"status": "approved"})
    web.rt.store.put("adapter", "notes", adapter.model_dump(mode="json"))
    changes = CHANGES[group] or {f"cluster/controllers/{member(web)}": False}
    typed = {"security__service__key": KEY} if group == "vulnerability" else {}
    asked = ask(web, changes, **typed)
    assert asked.status_code == 200, asked.text
    job = asked.json()
    assert job["steps"][0]["params"]["group"] == group
    state = lambda: web.get(f"/api/jobs/{job['id']}").json()["job"]["state"]  # noqa: E731
    web.portal.call(web.rt.dispatch)
    assert state() == "awaiting_approval"
    assert not web.rt.linkable(web.rt.engine.get(job["id"]))
    decide = {"fingerprint": job["fingerprint"]}
    made = web.post("/api/tokens", json={"name": "o", "role": "operator", "days": 1}).json()
    head = {"authorization": f"Bearer {made['token']}", "accept-language": "en"}
    admin_ai = Session("", "zorec", "Zorec", Role.ADMIN, "", 0, ai=True)
    for who in (ai_of(web.app), TestClient(bridge._As(web.app, admin_ai)),
                TestClient(web.app, headers=head)):  # fmt: skip
        assert who.post(f"/api/jobs/{job['id']}/approve", json=decide).status_code == 403
    assert state() == "awaiting_approval"
    r = robot_admin(web).post(f"/api/jobs/{job['id']}/approve", json=decide)
    assert r.status_code == (403 if group == "controllers" else 200), r.text


def test_a_value_this_node_cannot_open_yet_stops_neither_the_list_nor_the_job(client: Any) -> None:
    topic = "a-topic-nobody-else-reads"
    job = ask(client, {"notifications/topic": topic}).json()
    path, body = f"/api/jobs/{job['id']}", {"fingerprint": job["fingerprint"]}
    (row,) = [j for j in client.get("/api/jobs/waiting").json()["jobs"] if j["id"] == job["id"]]
    assert topic in str(row["effects"])
    ring = dict(client.rt.vault.ring)
    client.rt.vault.ring.clear()
    (row,) = [j for j in client.get("/api/jobs/waiting").json()["jobs"] if j["id"] == job["id"]]
    assert row["effects"] == [job["steps"][0]["effect"]] and topic not in str(row)
    assert client.get(path).status_code == 200
    refused = client.post(f"{path}/approve", json=body)
    assert refused.status_code == 409 and "Try again in a moment" in refused.json()["detail"]
    assert client.get(path).json()["job"]["state"] == "awaiting_approval"
    client.rt.vault.ring.update(ring)
    assert approve(client, job)["state"] == "succeeded"
    assert client.get("/api/notifications").json()["topic"] == topic


@pytest.mark.parametrize("end", ["succeeded", "rejected", "failed", "stale", "replaced"])
def test_a_sealed_value_goes_with_its_job(client: Any, monkeypatch: Any, end: str) -> None:
    left = lambda: {d["id"] for d in client.rt.store.list(settings_change.WAITING)}  # noqa: E731
    change = {"catalog/sources": [GITHUB]}
    job = ask(client, change, catalog__tokens__gh=TOKEN).json()
    staged = job["steps"][0]["params"]["secrets"]["catalog/tokens/gh"]
    assert left() == {staged} and TOKEN not in stored(client)
    path, body = f"/api/jobs/{job['id']}", {"fingerprint": job["fingerprint"]}
    if end == "succeeded":
        assert approve(client, job)["state"] == end
    elif end == "rejected":
        assert client.post(f"{path}/reject", json={"reason": ""}).status_code == 200
    elif end == "failed":

        async def refused(*_a: Any) -> None:
            raise settings_change.Refused("It cannot be saved.")

        monkeypatch.setattr(settings_change.GROUPS["sources"], "save", refused)
        done = approve(client, job)
        assert done["state"] == end
        assert "manual follow-up" in done["message"], "saving had begun: nobody knows"
    elif end == "stale":
        other = ask(robot_admin(client), {"catalog/sources": [GITHUB | {"owner": "other"}]})
        assert approve(client, other.json())["state"] == "succeeded"
        assert left() == {staged}, "it still waits"
        assert client.post(f"{path}/approve", json=body).status_code == 409
        assert client.get(path).json()["job"]["state"] == "cancelled"
    else:
        newer = ask(client, change, catalog__tokens__gh=TOKEN + "x").json()
        assert client.get(path).json()["job"]["state"] == "cancelled"
        assert left() == {newer["steps"][0]["params"]["secrets"]["catalog/tokens/gh"]} != {staged}
        client.post(f"/api/jobs/{newer['id']}/reject", json={"reason": ""})
    assert left() == set()


def test_a_node_with_the_first_part_only_is_named_for_connections(
    client: Any, monkeypatch: Any
) -> None:
    lacks = lambda _rt, feature, **_k: ["cellar"] if feature == "settings-job-2" else []  # noqa: E731
    monkeypatch.setattr(settings_change, "old_nodes", lacks)
    r = client.put(SOURCES, json={"sources": [GITHUB]})
    assert r.status_code == 409 and "cellar" in r.json()["detail"]
    waits(client, client.put("/api/catalog/look", json={"interval_hours": 2}))


def test_a_leader_with_the_first_part_only_lets_them_wait(client: Any) -> None:
    """It knows the two actions of part one and not the third: such a job is to it one with
    an unknown action, which it neither approves nor stumbles over."""
    rt = client.rt
    job = waits(client, client.put(SOURCES, json={"sources": [GITHUB]}))
    known = rt.engine.registry._actions
    rt.engine.registry._actions = {k: v for k, v in known.items() if k != settings_change.CONNECT}
    try:
        body = {"fingerprint": job["fingerprint"]}
        assert client.post(f"/api/jobs/{job['id']}/approve", json=body).status_code == 409
        assert rt.engine.get(job["id"]).state == "awaiting_approval"
    finally:
        rt.engine.registry._actions = known
    assert approve(client, job)["state"] == "succeeded"


def test_a_change_that_did_not_hold_goes_back(client: Any, trust: Any, monkeypatch: Any) -> None:
    async def unconfirmed(*_a: Any) -> bool:
        return False

    monkeypatch.setattr(settings_change._Change, "verify", unconfirmed)
    node = member(client)
    kept = lambda: [  # noqa: E731
        client.get(SOURCES).json(), client.get("/api/directory").json()["mode"],
        client.rt.store.get(directory.KIND, directory.SETTINGS).get("connection"),
        client.rt.store.get("node", node)["labels"].get("voter"),
    ]  # fmt: skip
    client.rt.store.put(directory.KIND, directory.SETTINGS, {"mode": "disabled"})
    before = kept()
    for path, body in (
        (SOURCES, {"sources": [GITHUB]}),
        ("/api/directory/external", external(trust)),
        (f"/api/cluster/nodes/{node}/controller", {"may": False}),
    ):
        done = approve(client, waits(client, client.put(path, json=body)))
        assert done["state"] == "rolled_back", done
        assert kept() == before


@pytest.mark.parametrize("key", ["catalog/sources", ADDRESS, "directory/external/authority"])
def test_the_list_names_them_with_a_page(client: Any, key: str) -> None:
    entry = index(client)[key]
    assert entry["name"] and entry["page"] and entry["role"] == "admin"
