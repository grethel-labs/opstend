"""Settings that take their value from a subscription (workloads.subscribed): bound at
installation and on the tab, stored like every secret with its source, and followed by
one ordinary job when the source changes. Values made up for the demo."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import JobState
from opstend.runtime import Runtime
from opstend.subscriptions import changes, lookup
from opstend.workloads import configure, holdback, subscribed
from opstend.workloads.models import Workload

NEW = "demo-tmdb-changed-not-real"


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def found(value: str = NEW, where: str = "openbao-household"):
    async def resolve(rt, service, holder, need=None):
        return lookup.Found(fields={"api_key": value}, found_in=where)

    return resolve


def unavailable(source: str):
    async def resolve(rt, service, holder, need=None):
        raise lookup.SourceUnavailable(source, f"{source} cannot be read now")

    return resolve


def nothing():
    async def resolve(rt, service, holder, need=None):
        return None

    return resolve


def media(client) -> Workload:
    return Workload.model_validate(client.rt.store.get("workload", "media-library"))


def held(client, name: str) -> tuple[str, dict]:
    w = media(client)
    env = {"tmdb_key": "TMDB_API_KEY"}[name]
    doc = client.rt.store.get("secret", w.secrets[env])
    return client.rt.vault.reveal(w.secrets[env]), doc


def install(client, **more):
    body = {
        "adapter": "media-library",
        "id": "films",
        "name": "Films",
        "settings": {"admin_email": "anna@example.org"},
        "secrets": {"mail_password": "demo-mail-not-real"},
        **more,
    }
    return client.post("/api/workloads", json=body)


def test_an_installation_takes_the_value_from_the_households_entry(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    r = install(client, subscriptions={"tmdb": "household"})
    assert r.status_code == 200, r.text
    assert NEW not in r.text  # the job names the setting, never its value
    w = Workload.model_validate(client.rt.store.get("workload", "films-sbx"))
    assert w.subscriptions == {"tmdb": "household"}
    secret_id = w.secrets["TMDB_API_KEY"]
    assert client.rt.vault.reveal(secret_id) == NEW
    assert client.rt.store.get("secret", secret_id)["source"] == {
        "service": "tmdb", "field": "api_key", "holder": "household",
        "found_in": "openbao-household",
    }  # fmt: skip


def test_an_installation_refuses_what_cannot_be_bound(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    typed = install(client, subscriptions={"tmdb": "household"},
                    secrets={"mail_password": "x", "tmdb_key": "typed"})  # fmt: skip
    assert typed.status_code == 422 and "Type it instead" in typed.text
    nobody = install(client, subscriptions={"tmdb": "person:nobody"})
    assert nobody.status_code == 422 and "not in the Directory" in nobody.text
    other = install(client, subscriptions={"spotify": "household"})
    assert other.status_code == 422 and "takes nothing from spotify" in other.text
    monkeypatch.setattr(lookup, "resolve", nothing())
    empty = install(client, subscriptions={"tmdb": "household"})
    assert empty.status_code == 422 and "Nothing is stored" in empty.text
    monkeypatch.setattr(lookup, "resolve", unavailable("openbao"))
    waits = install(client, subscriptions={"tmdb": "household"})
    assert waits.status_code == 503 and "openbao cannot be read now" in waits.text
    assert client.rt.store.get("workload", "films-sbx") is None


def test_typed_stays_possible(client):
    r = install(client, subscriptions={"tmdb": "typed"},
                secrets={"mail_password": "x", "tmdb_key": "demo-typed-not-real"})  # fmt: skip
    assert r.status_code == 200, r.text
    w = Workload.model_validate(client.rt.store.get("workload", "films-sbx"))
    assert w.subscriptions == {"tmdb": "typed"}
    assert "source" not in client.rt.store.get("secret", w.secrets["TMDB_API_KEY"])


def approve(client, job: dict) -> str:
    client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    for _ in range(100):
        state = client.get(f"/api/jobs/{job['id']}").json()["job"]["state"]
        if state in ("succeeded", "failed", "rolled_back"):
            return state
        asyncio.run(asyncio.sleep(0.05))
    return state


def test_the_tab_changes_the_binding_with_a_job(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    r = client.post("/api/workloads/media-library/settings",
                    json={"subscriptions": {"tmdb": "person:demo"}})  # fmt: skip
    assert r.status_code == 200, r.text
    job = r.json()
    assert NEW not in json.dumps(job)
    assert job["steps"][0]["params"]["subscriptions"] == {"tmdb": "person:demo"}
    assert approve(client, job) == "succeeded"
    assert media(client).subscriptions == {"tmdb": "person:demo"}
    value, doc = held(client, "tmdb_key")
    assert value == NEW and doc["source"]["holder"] == "person:demo"
    # A value typed for a bound setting is refused; "typed" first, then it may be typed.
    typed = client.post("/api/workloads/media-library/settings",
                        json={"secrets": {"tmdb_key": "demo-typed-not-real"}})  # fmt: skip
    assert typed.status_code == 422


def test_the_tab_shows_what_the_lookup_finds_now(client, monkeypatch):
    def tmdb():
        blocks = client.get("/api/workloads/media-library/config").json()["blocks"]
        item = next(i for b in blocks for i in b["items"] if i["name"] == "tmdb_key")
        assert item["value"] is None
        return item["subscription"]

    monkeypatch.setattr(lookup, "resolve", found("demo-value"))
    assert (tmdb()["state"], tmdb()["note"]) == (None, None)
    monkeypatch.setattr(lookup, "resolve", found())
    assert tmdb()["found_in"] == "openbao-household" and tmdb()["state"] == "changed"
    assert "changed" in tmdb()["note"]
    monkeypatch.setattr(lookup, "resolve", nothing())
    assert (tmdb()["found_in"], tmdb()["state"]) == ("gone", "gone")
    assert "Source gone" in tmdb()["note"]
    monkeypatch.setattr(lookup, "resolve", unavailable("openbao"))
    assert (tmdb()["found_in"], tmdb()["state"]) == ("openbao-household", "waits")
    assert "Waits for OpenBao" in tmdb()["note"]
    monkeypatch.setattr(lookup, "resolve", unavailable("vault"))
    assert tmdb()["state"] == "unreadable" and "password manager" in tmdb()["note"]
    text = client.get("/api/workloads/media-library/config").text
    assert NEW not in text and "demo-value" not in text


def follow(client) -> str | None:
    return client.portal.call(configure.follow_source, client.rt, "media-library", "system", "test")


def test_follow_source_makes_one_job_only_when_the_value_changed(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found("demo-value"))
    assert follow(client) is None  # the same value: nothing to do
    monkeypatch.setattr(lookup, "resolve", nothing())
    assert follow(client) is None  # source gone: the application keeps its value
    monkeypatch.setattr(lookup, "resolve", unavailable("vault"))
    assert follow(client) is None
    monkeypatch.setattr(lookup, "resolve", found())
    job_id = follow(client)
    assert job_id
    job = client.get(f"/api/jobs/{job_id}").json()
    assert job["job"]["state"] == "awaiting_approval"  # approved like a change by a person
    assert job["job"]["steps"][0]["action"] == "workload.configure"
    assert NEW not in json.dumps(job)
    assert approve(client, job["job"]) == "succeeded"
    value, doc = held(client, "tmdb_key")
    assert value == NEW and doc["source"]["found_in"] == "openbao-household"
    assert NEW not in json.dumps(client.get(f"/api/jobs/{job_id}").json())
    assert follow(client) is None  # taken over: the same again


def test_a_sandbox_keeps_its_values_and_gets_no_job(client, monkeypatch):
    # `workload.configure` changes only applications in operation: the job could only fail.
    doc = {**client.rt.store.get("workload", "media-library"), "environment": "sandbox"}
    put = {"op": "put", "kind": "workload", "id": "media-library", "data": doc}
    client.portal.call(client.rt.write, put)
    monkeypatch.setattr(lookup, "resolve", found())
    assert follow(client) is None
    blocks = client.get("/api/workloads/media-library/config").json()["blocks"]
    item = next(i for b in blocks for i in b["items"] if i["name"] == "tmdb_key")
    assert item["subscription"]["state"] == "changed"
    assert "sandbox keeps" in item["subscription"]["note"]


def test_a_binding_is_held_back_while_a_node_does_not_know_it(client):
    from types import SimpleNamespace

    from opstend.core.models import Node

    data = media(client).model_dump(mode="json")
    stored: dict = {"x": {**data, "id": "x", "subscriptions": {}}, data["id"]: data}
    old = [Node(id="old", name="node-old", address="10.0.0.9", features=[])]
    rt = SimpleNamespace(
        demo=False,
        fleet=lambda: SimpleNamespace(nodes=lambda: old),
        store=SimpleNamespace(get=lambda kind, key: stored.get(key), list=lambda kind: []),
    )
    with pytest.raises(holdback.HeldBack):
        holdback.hold_back(
            rt, {"op": "put", "kind": "workload", "id": "x", "data": {**data, "id": "x"}}
        )
    # One that has it already goes on being written.
    holdback.hold_back(rt, {"op": "put", "kind": "workload", "id": data["id"], "data": data})


def test_check_names_services_and_holders(client):
    adapter = Workload.model_validate(client.rt.store.get("workload", "media-library"))
    from opstend.workloads import redefine

    found_adapter = redefine.definition(adapter, client.rt.adapters().get("media-library"))
    admin = subscribed.Binder(admin=True, person=None)
    assert subscribed.check(client.rt, found_adapter, {"tmdb": "typed"}, admin) == {"tmdb": "typed"}
    assert subscribed.check(client.rt, found_adapter, {"tmdb": "person:demo"}, admin)
    with pytest.raises(ValueError):
        subscribed.check(client.rt, found_adapter, {"tmdb": "anybody"}, admin)


def test_a_persons_entry_bound_to_an_application_is_in_the_audit(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    r = client.post("/api/workloads/media-library/settings",
                    json={"subscriptions": {"tmdb": "person:demo"}})  # fmt: skip
    assert r.status_code == 200, r.text
    entries = [e for e in client.rt.audit.entries() if e["action"] == "workload.subscription.bind"]
    assert entries and entries[-1]["target"] == "workload/media-library"
    assert entries[-1]["detail"] == {"service": "tmdb", "holder": "person:demo"}
    assert NEW not in json.dumps(entries)


def test_a_newer_change_replaces_the_waiting_job_and_its_secrets(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found("demo-first-not-real"))
    first = follow(client)
    first_ids = client.get(f"/api/jobs/{first}").json()["job"]["steps"][0]["params"]["secrets"]
    # A change a person made waits too, and stays.
    person = client.post("/api/workloads/media-library/settings",
                         json={"settings": {"library_name": "Our films"}}).json()  # fmt: skip
    monkeypatch.setattr(lookup, "resolve", found())
    second = follow(client)
    assert second and second != first
    old = client.get(f"/api/jobs/{first}").json()["job"]
    assert old["state"] == "cancelled" and "newer change" in old["message"]
    assert all(client.rt.store.get("secret", i) is None for i in first_ids.values())
    assert client.get(f"/api/jobs/{person['id']}").json()["job"]["state"] == "awaiting_approval"
    # Rejected, its secrets do not stay behind either.
    second_ids = client.get(f"/api/jobs/{second}").json()["job"]["steps"][0]["params"]["secrets"]
    assert client.post(f"/api/jobs/{second}/reject", json={"reason": "not now"}).status_code == 200
    assert all(client.rt.store.get("secret", i) is None for i in second_ids.values())
    assert held(client, "tmdb_key")[0] == "demo-value"  # the application keeps its value


def test_a_rejected_change_by_a_person_leaves_no_secret_behind(client):
    r = client.post("/api/workloads/media-library/settings",
                    json={"secrets": {"mail_password": "demo-mail-new-not-real"}})  # fmt: skip
    assert r.status_code == 200, r.text
    job = r.json()
    made = job["steps"][0]["params"]["secrets"]
    assert all(client.rt.store.get("secret", i) for i in made.values())
    used = set(media(client).secrets.values())
    assert client.post(f"/api/jobs/{job['id']}/reject", json={"reason": "no"}).status_code == 200
    assert all(client.rt.store.get("secret", i) is None for i in made.values())
    assert set(media(client).secrets.values()) == used  # what the application uses stays


def test_a_secret_another_open_job_names_stays(client):
    from opstend.workloads import subscribed as sub

    r = client.post("/api/workloads/media-library/settings",
                    json={"secrets": {"mail_password": "demo-mail-new-not-real"}})  # fmt: skip
    job = r.json()
    secret_id = next(iter(job["steps"][0]["params"]["secrets"].values()))
    other = client.rt.engine.get(job["id"]).model_copy(deep=True)
    other.id = "other-open-job"
    client.portal.call(client.rt.engine._save, other)
    rejected = client.rt.engine.get(job["id"]).model_copy(update={"state": "rejected"})
    client.portal.call(sub.left_behind, client.rt, rejected)
    assert client.rt.store.get("secret", secret_id) is not None


@pytest.mark.parametrize("state", ["rolled_back", "failed"])
def test_a_change_that_ended_without_its_secrets_leaves_none(client, state):
    from opstend.workloads import subscribed as sub

    r = client.post("/api/workloads/media-library/settings",
                    json={"secrets": {"mail_password": "demo-mail-new-not-real"}})  # fmt: skip
    job = r.json()
    secret_id = next(iter(job["steps"][0]["params"]["secrets"].values()))
    ended = client.rt.engine.get(job["id"]).model_copy(update={"state": state})
    client.portal.call(client.rt.engine._save, ended)
    assert client.rt.store.get("secret", secret_id) is None
    # A change that failed after the switch, whose application uses the secret, keeps it.
    r = client.post("/api/workloads/media-library/settings",
                    json={"secrets": {"mail_password": "demo-mail-other-not-real"}})  # fmt: skip
    job = r.json()
    secret_id = next(iter(job["steps"][0]["params"]["secrets"].values()))
    w = client.rt.store.get("workload", "media-library")
    w["secrets"]["MAIL_PASSWORD"] = secret_id
    client.rt.store.put("workload", "media-library", w)
    ended = client.rt.engine.get(job["id"]).model_copy(update={"state": state})
    client.portal.call(sub.left_behind, client.rt, ended)
    assert client.rt.store.get("secret", secret_id) is not None


def operator(client, name: str = "olga", directory: str | None = None):
    """An operator signed in; with `directory`, the Directory name of the account."""
    from test_users import PW, add, signed_in

    add(client, name, "operator")
    session = signed_in(client.app, name, PW)
    if directory:
        doc = client.rt.store.get("user", name)
        client.rt.store.put("user", name, {**doc, "source": "oidc", "directory_name": directory})
    return session


def never_read(monkeypatch):
    async def resolve(rt, service, holder, need=None):
        raise AssertionError("the entry was read")

    monkeypatch.setattr(lookup, "resolve", resolve)


def test_only_an_administrator_or_the_person_binds_a_persons_entry(client, monkeypatch):
    olga = operator(client, directory="olga")
    never_read(monkeypatch)
    jobs = len(client.rt.engine.list())
    other = {"subscriptions": {"tmdb": "person:anna"}}
    for r in (
        olga.post("/api/workloads/media-library/settings", json=other),
        olga.post(
            "/api/workloads/preview",
            json={"adapter": "media-library", "id": "films", "name": "Films", **other},
        ),
        olga.post(
            "/api/workloads",
            json={"adapter": "media-library", "id": "films", "name": "Films", **other},
        ),
    ):
        assert r.status_code == 403, r.text
        assert "Only an administrator or anna can let an application use anna's entry." in r.text
    assert len(client.rt.engine.list()) == jobs  # no job, and nothing was read
    # The household and a value typed instead stay an operator's to choose.
    monkeypatch.setattr(lookup, "resolve", found())
    household = olga.post("/api/workloads/media-library/settings",
                          json={"subscriptions": {"tmdb": "typed"}})  # fmt: skip
    assert household.status_code == 200, household.text


def test_a_person_binds_their_own_entry(client, monkeypatch):
    olga = operator(client, directory="olga")
    monkeypatch.setattr(subscribed, "people", lambda rt: {"olga", "anna"})
    monkeypatch.setattr(lookup, "resolve", found())
    mine = olga.post("/api/workloads/media-library/settings",
                     json={"subscriptions": {"tmdb": "person:olga"}})  # fmt: skip
    assert mine.status_code == 200, mine.text


def test_a_binding_sent_again_unchanged_is_no_new_one(client, monkeypatch):
    w = client.rt.store.get("workload", "media-library")
    client.rt.store.put(
        "workload", "media-library", {**w, "subscriptions": {"tmdb": "person:anna"}}
    )
    olga = operator(client)
    never_read(monkeypatch)
    again = olga.post("/api/workloads/media-library/settings",
                      json={"subscriptions": {"tmdb": "person:anna"},
                            "settings": {"library_name": "Our films"}})  # fmt: skip
    assert again.status_code == 200, again.text
    other = olga.post("/api/workloads/media-library/settings",
                      json={"subscriptions": {"tmdb": "person:ben"}})  # fmt: skip
    assert other.status_code == 403


def _job(client, job_id: str) -> dict:
    return client.get(f"/api/jobs/{job_id}").json()["job"]


def test_a_waiting_job_goes_when_its_entry_is_gone_or_no_longer_differs(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    first = follow(client)
    ids = _job(client, first)["steps"][0]["params"]["secrets"]
    monkeypatch.setattr(lookup, "resolve", unavailable("vault"))
    assert follow(client) is None  # nothing is known now: the job stays
    assert _job(client, first)["state"] == "awaiting_approval"
    monkeypatch.setattr(lookup, "resolve", nothing())
    assert follow(client) is None
    gone = _job(client, first)
    assert gone["state"] == "cancelled" and "is gone or no longer differs" in gone["message"]
    assert all(client.rt.store.get("secret", i) is None for i in ids.values())
    # The entry back at what the application has: the waiting job goes as well.
    monkeypatch.setattr(lookup, "resolve", found())
    second = follow(client)
    monkeypatch.setattr(lookup, "resolve", found("demo-value"))
    assert follow(client) is None
    assert _job(client, second)["state"] == "cancelled"
    assert held(client, "tmdb_key")[0] == "demo-value"


def _entry(client, holder: str = "household", at: float = 1.0) -> None:
    from opstend.subscriptions import store

    doc = {"id": f"{holder}:tmdb", "holder": holder, "service": "tmdb",
           "fields": ["api_key"], "by": "ada", "at": at}  # fmt: skip
    client.rt.store.put(store.ENTRY, doc["id"], doc)


def test_the_approval_holds_only_while_the_openbao_entry_is_as_it_was(client, monkeypatch):
    from opstend.subscriptions import store

    _entry(client)
    monkeypatch.setattr(lookup, "resolve", found())
    job = _job(client, follow(client))
    assert job["steps"][0]["params"]["sources"] == {
        "tmdb": {"holder": "household", "found_in": "openbao-household"}
    }
    _entry(client, at=2.0)  # changed again since the job was made
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code != 200 and _job(client, job["id"])["state"] == "cancelled"
    # Deleted since: refused as well.
    job = _job(client, follow(client))
    client.rt.store.delete(store.ENTRY, "household:tmdb")
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code != 200
    # As it was: the approval goes through.
    _entry(client)
    job = _job(client, follow(client))
    assert approve(client, job) == "succeeded"
    assert held(client, "tmdb_key")[0] == NEW


def _connected(client, organisation_id: str | None = "org-1") -> None:
    from opstend.subscriptions.vault import setup, snapshot

    value = json.dumps({"organisation": "OpsTend", "organisation_id": organisation_id})
    client.rt.store.set_meta(setup.META, value if organisation_id else "")
    doc = {"id": "Household/tmdb", "collection": "Household", "service": "tmdb",
           "items": [["item-1", "rev-1"]]}  # fmt: skip
    client.rt.store.put(snapshot.KIND, doc["id"], doc)


def test_the_approval_holds_only_while_the_password_manager_is_connected(client, monkeypatch):
    from opstend.subscriptions.vault import snapshot

    _connected(client)
    monkeypatch.setattr(lookup, "resolve", found(where="vault-household"))
    job = _job(client, follow(client))
    _connected(client, None)  # disconnected since
    client.rt.store.delete(snapshot.KIND, "Household/tmdb")
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code != 200 and _job(client, job["id"])["state"] == "cancelled"
    # A newer revision of the entry: refused too.
    _connected(client)
    job = _job(client, follow(client))
    doc = client.rt.store.get(snapshot.KIND, "Household/tmdb")
    client.rt.store.put(snapshot.KIND, doc["id"], {**doc, "items": [["item-1", "rev-2"]]})
    r = client.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert r.status_code != 200
    # Connected and the entry unchanged: the approval goes through.
    _connected(client)
    job = _job(client, follow(client))
    assert approve(client, job) == "succeeded"


def test_disconnecting_withdraws_the_jobs_that_read_the_password_manager(client, monkeypatch):
    from opstend.subscriptions.vault import job as vault_job

    _connected(client)
    monkeypatch.setattr(lookup, "resolve", found(where="vault-household"))
    from_vault = follow(client)
    assert client.portal.call(vault_job.withdraw_followers, client.rt) == [from_vault]
    gone = _job(client, from_vault)
    assert gone["state"] == "cancelled" and "disconnected" in gone["message"]
    # One from OpenBao is not the password manager's: it stays.
    monkeypatch.setattr(lookup, "resolve", found())
    from_bao = follow(client)
    assert client.portal.call(vault_job.withdraw_followers, client.rt) == []
    assert _job(client, from_bao)["state"] == "awaiting_approval"


def follow_jobs(client) -> list:
    key = subscribed.followed_key("media-library")
    return [j for j in client.rt.engine.list() if j.idempotency_key == key]


def catch_up(client) -> list[str]:
    return client.portal.call(changes.caught_up, client.rt, "system")


def tmdb_item(client) -> dict:
    blocks = client.get("/api/workloads/media-library/config").json()["blocks"]
    item = next(i for b in blocks for i in b["items"] if i["name"] == "tmdb_key")
    return item["subscription"]


def fail(client, job_id: str) -> None:
    job = client.rt.engine.get(job_id)
    job.state = JobState.FAILED
    client.portal.call(client.rt.engine._save, job)


def in_environment(client, environment: str) -> None:
    doc = {**client.rt.store.get("workload", "media-library"), "environment": environment}
    put = {"op": "put", "kind": "workload", "id": "media-library", "data": doc}
    client.portal.call(client.rt.write, put)


def test_a_sandbox_taken_into_operation_follows_at_the_next_run(client, monkeypatch):
    """#648: the change was noticed while it was a sandbox; no later read names it again."""
    in_environment(client, "sandbox")
    monkeypatch.setattr(lookup, "resolve", found())
    assert catch_up(client) == []
    in_environment(client, "production")
    assert len(catch_up(client)) == 1
    assert catch_up(client) == []  # that one waits


def test_after_a_failed_job_the_tab_offers_to_take_the_value_over(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    job = follow(client)
    assert "once it is approved" in tmdb_item(client)["note"] and not tmdb_item(client)["take"]
    fail(client, job)
    assert catch_up(client) == []  # it does not try the same again by itself
    shown = tmdb_item(client)
    assert shown["take"] and "did not succeed" in shown["note"]
    r = client.post("/api/subscriptions/follow/media-library")
    assert r.status_code == 200, r.text
    assert r.json()["job"] != job and NEW not in r.text
    assert not tmdb_item(client)["take"]


def test_a_refused_job_does_not_come_back_by_itself(client, monkeypatch):
    monkeypatch.setattr(lookup, "resolve", found())
    job = follow(client)
    client.portal.call(client.rt.engine.reject, job, "anna")
    assert catch_up(client) == [] and len(follow_jobs(client)) == 1
    assert "was refused" in tmdb_item(client)["note"] and tmdb_item(client)["take"]
    # Another change of the entry is another question.
    monkeypatch.setattr(subscribed, "source_facts", lambda db, followed: ["changed again"])
    assert len(catch_up(client)) == 1


def test_what_a_job_notes_of_the_entry_says_nothing_of_its_value(client, monkeypatch):
    """It lies in the job's parameters: a digest of the value could be guessed."""
    noted = []
    for value in ("demo-first-not-real", "demo-second-not-real"):
        monkeypatch.setattr(lookup, "resolve", found(value))
        job = follow(client)
        noted.append(client.get(f"/api/jobs/{job}").json()["job"]["steps"][0]["params"]["seen"])
    assert noted[0] == noted[1]  # the same entry, whatever it holds


def test_the_tab_counts_the_secrets_like_settings_secrets(client):
    """#649: a subscription's credential is a stored secret like the others."""
    tab = client.get("/api/workloads/media-library/config").json()
    rows = client.get("/api/secrets/applications").json()["applications"]
    row = next(r for r in rows if r["id"] == "media-library")
    assert tab["secrets_held"] == row["secrets"]
    assert row["secrets"] > len(next(b for b in tab["blocks"] if b["kind"] == "secrets")["items"])


def test_an_application_taken_into_operation_counts_the_secrets_it_holds(client):
    """#649: after a sandbox is taken into operation its secrets are still filed under
    the sandbox's name; the application holds them all the same."""
    before = client.get("/api/workloads/media-library/config").json()["secrets_held"]
    assert before > 0
    for doc in client.rt.store.list("secret"):
        if doc.get("owner") == "workload/media-library":
            moved = {**doc, "owner": "workload/media-library-sbx"}
            put = {"op": "put", "kind": "secret", "id": doc["id"], "data": moved}
            client.portal.call(client.rt.write, put)
    assert client.get("/api/workloads/media-library/config").json()["secrets_held"] == before
    rows = client.get("/api/secrets/applications").json()["applications"]
    assert next(r for r in rows if r["id"] == "media-library")["secrets"] == before
