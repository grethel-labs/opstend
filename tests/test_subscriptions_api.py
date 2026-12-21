"""The API of the page Subscriptions (docs/design-subscriptions.md): who sees what, who
may set and reveal which entry, and that no value leaves OpsTend otherwise."""

import json
import logging

import pytest
from fastapi.testclient import TestClient

from appbao import in_use, install, real_runtime
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.subscriptions import services, store

PW = "a long enough password"
# Made-up test values, never real credentials.
ANNA = "made-up-anna-password"
HOME = "made-up-household-password"


@pytest.fixture
def rt(tmp_path, monkeypatch):
    runtime = real_runtime(tmp_path)
    monkeypatch.setattr(runtime, "fresh", lambda: False)
    for kind in (store.ENTRY, services.KIND):  # the demo's, which this is not
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    people = {
        "boss": {"role": "admin"},  # a local account
        "carl": {"role": "admin", "source": "oidc", "directory_name": "carl"},
        "anna": {"role": "viewer", "source": "oidc", "directory_name": "anna"},
        "ben": {"role": "ai", "source": "oidc", "directory_name": "ben"},
    }
    for uid, more in people.items():
        runtime.store.put(
            "user", uid, {"id": uid, "name": uid, "password": hash_password(PW), **more}
        )
    return runtime


@pytest.fixture
def bao(monkeypatch):
    return install(monkeypatch)


def signed_in(rt, name, n):
    client = TestClient(build_app(rt), client=(f"10.1.0.{n}", 4000))
    r = client.post("/api/session", json={"username": name, "password": PW})
    assert r.status_code == 200, r.text
    client.headers["x-csrf-token"] = r.json()["csrf"]
    return client


async def test_household_and_own_entries_from_set_to_reveal(rt, bao, caplog):
    caplog.set_level(logging.DEBUG)
    await in_use(rt, bao)
    carl, anna = signed_in(rt, "carl", 1), signed_in(rt, "anna", 2)
    r = carl.put("/api/subscriptions/household/spotify",
                 json={"fields": {"username": "home", "password": HOME}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["fields"] == ["password", "username"]
    r = anna.put(
        "/api/subscriptions/mine/spotify", json={"fields": {"username": "anna", "password": ANNA}}
    )
    assert r.status_code == 200, r.text
    # The overall view: who has it, which fields, from where - and no value.
    page = anna.get("/api/subscriptions")
    assert page.status_code == 200
    spotify = next(s for s in page.json()["services"] if s["id"] == "spotify")
    assert {h["holder"]: h["found_in"] for h in spotify["holders"]} == {
        "household": "openbao-household", "person:anna": "openbao-person"}  # fmt: skip
    assert spotify["holders"][0]["filled"] == {"username": True, "password": True}
    assert page.json()["categories"] == list(services.CATEGORIES)
    assert page.json()["vault"] == {"connected": False, "state": "setup", "last_sync": None}
    # Mine: only Anna's own.
    mine = anna.get("/api/subscriptions/mine").json()
    assert mine["person"] == "anna"
    held = [(s["id"], h["holder"], h["mine"]) for s in mine["services"] for h in s["holders"]]
    assert held == [("spotify", "person:anna", True)]
    # Reveal: each owner their own, recorded, not cached.
    shown = anna.post("/api/subscriptions/mine/spotify/reveal", json={"field": "password"})
    assert shown.status_code == 200 and shown.json() == {"field": "password", "value": ANNA}
    assert shown.headers["cache-control"] == "no-store"
    shown = carl.post("/api/subscriptions/household/spotify/reveal", json={"field": "password"})
    assert shown.json()["value"] == HOME
    actions = [e["action"] for e in rt.audit.entries(50)]
    assert actions.count("subscription.reveal") == 2 and actions.count("subscription.put") == 2
    # Nothing of a value anywhere else.
    kept = json.dumps(rt.store.list(store.ENTRY)) + json.dumps(rt.audit.entries(100), default=str)
    for text in (kept, page.text, json.dumps(mine), caplog.text):
        assert ANNA not in text and HOME not in text


async def test_an_administrator_never_reads_a_persons_entry(rt, bao):
    await in_use(rt, bao)
    anna, carl, boss = signed_in(rt, "anna", 1), signed_in(rt, "carl", 2), signed_in(rt, "boss", 3)
    anna.put(
        "/api/subscriptions/mine/spotify", json={"fields": {"username": "anna", "password": ANNA}}
    )
    # Through Mine an administrator reaches only their own entries; there is no other way.
    for admin in (carl, boss):
        r = admin.post("/api/subscriptions/mine/spotify/reveal", json={"field": "password"})
        assert r.status_code in (404, 409) and ANNA not in r.text
        r = admin.post("/api/subscriptions/household/spotify/reveal", json={"field": "password"})
        assert r.status_code == 404 and ANNA not in r.text
        for crafted in ("person:anna", "people%2Fanna%2Fspotify", "..%2Fpeople%2Fanna%2Fspotify"):
            r = admin.post(
                f"/api/subscriptions/household/{crafted}/reveal", json={"field": "password"}
            )
            assert r.status_code in (404, 405, 422) and ANNA not in r.text
        assert admin.delete("/api/subscriptions/household/spotify").status_code == 404
    paths = {route.path for route in build_app(rt).routes}
    assert not any(
        "{person}" in p or "people" in p for p in paths if p.startswith("/api/subscriptions")
    )
    assert bao.data["subscriptions/people/anna/spotify"]["data"]["password"] == ANNA


async def test_a_local_account_has_no_subscriptions_of_its_own(rt, bao):
    await in_use(rt, bao)
    boss = signed_in(rt, "boss", 1)
    mine = boss.get("/api/subscriptions/mine").json()
    assert mine["person"] is None and all(not s["holders"] for s in mine["services"])
    r = boss.put("/api/subscriptions/mine/spotify", json={"fields": {"username": "x"}})
    assert r.status_code == 409 and "Directory" in r.json()["detail"]
    assert not any(k.startswith("subscriptions/") for k in bao.data)


async def test_who_may_call_what(rt, bao):
    await in_use(rt, bao)
    anna, ben = signed_in(rt, "anna", 1), signed_in(rt, "ben", 2)
    body = {"fields": {"username": "x", "password": "made-up"}}
    # A viewer sees the page, changes nothing of the household's, adds no service.
    assert anna.put("/api/subscriptions/household/spotify", json=body).status_code == 403
    assert (
        anna.post(
            "/api/subscriptions/household/spotify/reveal", json={"field": "username"}
        ).status_code
        == 403
    )
    assert (
        anna.post(
            "/api/subscriptions/services", json={"id": "x", "name": "x", "category": "music"}
        ).status_code
        == 403
    )
    # A person with only the role ai reaches their own subscriptions and nothing else of the page.
    assert ben.get("/api/subscriptions").status_code == 403
    assert ben.put("/api/subscriptions/mine/spotify", json=body).status_code == 200
    assert ben.get("/api/subscriptions/mine").json()["person"] == "ben"
    assert (
        ben.post("/api/subscriptions/mine/spotify/reveal", json={"field": "username"}).json()[
            "value"
        ]
        == "x"
    )


async def test_an_api_token_reveals_nothing(rt, bao):
    await in_use(rt, bao)
    carl = signed_in(rt, "carl", 1)
    carl.put("/api/subscriptions/household/tmdb", json={"fields": {"api_key": HOME}})
    made = carl.post("/api/tokens", json={"name": "script", "role": "admin"})
    assert made.status_code == 201, made.text
    token = TestClient(build_app(rt), client=("10.1.0.9", 4000))
    token.headers["authorization"] = f"Bearer {made.json()['token']}"
    assert token.get("/api/subscriptions").status_code == 200
    for path in ("/api/subscriptions/household/tmdb/reveal", "/api/subscriptions/mine/tmdb/reveal"):
        r = token.post(path, json={"field": "api_key"})
        assert r.status_code == 403 and HOME not in r.text
    assert token.get("/api/subscriptions/mine").status_code == 403


async def test_bad_input_is_refused_with_a_sentence(rt, bao):
    await in_use(rt, bao)
    carl = signed_in(rt, "carl", 1)
    for service, fields in (("spotify", {"api_key": "x"}), ("spotify", {"username": ""}),
                            ("no-such", {"username": "x"}), ("tmdb", {})):  # fmt: skip
        r = carl.put(f"/api/subscriptions/household/{service}", json={"fields": fields})
        assert r.status_code == 422, (service, r.text)
    bao.sealed = True
    r = carl.put("/api/subscriptions/household/tmdb", json={"fields": {"api_key": HOME}})
    assert r.status_code == 503 and "OpenBao" in r.text and HOME not in r.text


async def test_a_service_of_the_fleets_own(rt, bao):
    await in_use(rt, bao)
    carl = signed_in(rt, "carl", 1)
    new = {"id": "my-radio", "name": "My radio", "category": "music", "domains": ["radio.example"]}
    r = carl.post("/api/subscriptions/services", json=new)
    assert (
        r.status_code == 200 and r.json()["own"] and r.json()["fields"] == ["username", "password"]
    )
    assert carl.post("/api/subscriptions/services", json=new).status_code == 409
    assert (
        carl.post("/api/subscriptions/services", json={**new, "id": "spotify"}).status_code == 409
    )
    for bad in ({**new, "id": "Bad Id"}, {**new, "id": "x2", "category": "radio"},
                {**new, "id": "x3", "fields": ["pin"]}):  # fmt: skip
        assert carl.post("/api/subscriptions/services", json=bad).status_code == 422
    listed = carl.get("/api/subscriptions").json()["services"]
    assert next(s for s in listed if s["id"] == "my-radio")["own"]
    assert carl.put("/api/subscriptions/household/my-radio",
                    json={"fields": {"username": "a", "password": "made-up"}}).status_code == 200  # fmt: skip


async def test_used_by_follows_the_binding_of_applications(rt, bao):
    await in_use(rt, bao)
    rt.store.put("workload", "jelly", {"id": "jelly", "name": "Jellyfin", "state": "running",
                                       "subscriptions": {"spotify": "person:anna", "tmdb": "household",
                                                         "trakt": "typed"}})  # fmt: skip
    anna = signed_in(rt, "anna", 1)
    listed = {s["id"]: s["used_by"] for s in anna.get("/api/subscriptions").json()["services"]}
    assert listed["spotify"] == [{"workload": "jelly", "name": "Jellyfin", "holder": "person:anna"}]
    assert listed["tmdb"][0]["holder"] == "household" and listed["trakt"] == []
    mine = {s["id"]: s["used_by"] for s in anna.get("/api/subscriptions/mine").json()["services"]}
    assert mine["spotify"] and mine["tmdb"] == []


async def test_the_demo_has_entries_to_show(tmp_path):
    from opstend.config import Config
    from opstend.runtime import Runtime

    demo = Runtime(Config(data_dir=str(tmp_path)), demo=True, demo_delay=0.0)
    client = TestClient(build_app(demo))
    client.get("/api/session")
    page = client.get("/api/subscriptions").json()
    holders = {(s["id"], h["holder"]) for s in page["services"] for h in s["holders"]}
    assert {
        ("netflix", "household"),
        ("spotify", "person:demo"),
        ("steam", "person:ben"),
    } <= holders
    assert any(s["own"] for s in page["services"])
    mine = client.get("/api/subscriptions/mine").json()
    assert mine["person"] == "demo"
    assert {s["id"] for s in mine["services"] if s["holders"]} == {"spotify", "audible"}
    shown = client.post("/api/subscriptions/mine/spotify/reveal", json={"field": "password"},
                        headers={"x-csrf-token": client.get("/api/session").json()["csrf"]})  # fmt: skip
    assert shown.status_code == 200 and shown.json()["value"] == "demo-value"


async def test_other_peoples_entries_are_for_administrators_only(rt, bao):
    await in_use(rt, bao)
    anna, carl, ben = signed_in(rt, "anna", 1), signed_in(rt, "carl", 2), signed_in(rt, "ben", 3)
    body = {"fields": {"username": "x", "password": "made-up"}}
    assert anna.put("/api/subscriptions/mine/spotify", json=body).status_code == 200
    assert ben.put("/api/subscriptions/mine/spotify", json=body).status_code == 200
    assert carl.put("/api/subscriptions/household/spotify", json=body).status_code == 200
    rt.store.put("workload", "jelly", {"id": "jelly", "name": "Jellyfin", "state": "running",
                                       "subscriptions": {"spotify": "person:ben"}})  # fmt: skip

    def spotify(client):
        found = next(
            s for s in client.get("/api/subscriptions").json()["services"] if s["id"] == "spotify"
        )
        return {h["holder"]: h["mine"] for h in found["holders"]}, found["used_by"]

    # A viewer sees the household's and their own, marked as theirs; nobody else's.
    assert spotify(anna) == ({"household": False, "person:anna": True}, [])
    # An administrator sees everyone's, and their own (none here) as mine.
    holders, used = spotify(carl)
    assert holders == {"household": False, "person:anna": False, "person:ben": False}
    assert used == [{"workload": "jelly", "name": "Jellyfin", "holder": "person:ben"}]


# -- the password manager -------------------------------------------------------------------

MASTER = "made-up-master-password"  # a made-up test value


async def test_the_vault_without_a_password_manager(rt, bao, caplog):
    caplog.set_level(logging.DEBUG)
    await in_use(rt, bao)
    carl, anna = signed_in(rt, "carl", 1), signed_in(rt, "anna", 2)
    state = carl.get("/api/subscriptions/vault")
    assert state.status_code == 200 and state.json()["connected"] is False
    assert anna.get("/api/subscriptions/vault").status_code == 403
    assert state.json()["state"] == "setup"  # "pending" is for a connection not read yet
    none = {"connected": False, "state": "setup", "last_sync": None}
    assert carl.get("/api/subscriptions").json()["vault"] == none
    assert anna.get("/api/subscriptions").json()["vault"] == none  # every role sees the state
    body = {"connected": True, "client_id": "user.made-up", "client_secret": MASTER + "-s",
            "password": MASTER}  # fmt: skip
    refused = carl.put("/api/subscriptions/vault", json=body)
    assert refused.status_code == 422 and "Vaultwarden" in refused.json()["detail"]
    assert anna.put("/api/subscriptions/vault", json=body).status_code == 403
    # A body that does not fit is refused without being repeated.
    odd = carl.put("/api/subscriptions/vault", json={**body, "connected": "perhaps"})
    assert odd.status_code == 422
    for text in (refused.text, odd.text, caplog.text, json.dumps(rt.audit.entries(100), default=str),
                 json.dumps(rt.store.dump(), default=str)):  # fmt: skip
        assert MASTER not in text


async def test_connecting_answers_a_job_and_nothing_of_the_sign_in(rt, bao, monkeypatch):
    from opstend.subscriptions.vault import job as vault_job

    await in_use(rt, bao)
    asked = []

    async def request(rt_, user, body):
        asked.append((user, body.client_id, body.password.get_secret_value()))
        return type("Made", (), {"id": "job-1"})()

    monkeypatch.setattr(vault_job, "request", request)
    carl = signed_in(rt, "carl", 1)
    body = {"connected": True, "client_id": "user.made-up", "client_secret": "made-up-s",
            "password": MASTER}  # fmt: skip
    made = carl.put("/api/subscriptions/vault", json=body)
    assert made.status_code == 200 and made.json() == {"job": "job-1"}
    assert asked == [("carl", "user.made-up", MASTER)]


async def test_sync_now_for_operators(rt, bao, monkeypatch):
    from opstend.subscriptions import vault
    from opstend.subscriptions.vault.snapshot import SyncResult, VaultStatus

    await in_use(rt, bao)

    async def sync(rt_):
        status = VaultStatus(connected=True, state="ok", organisation="OpsTend",
                             collections=["Household", "anna"], last_sync="2026-12-21T11:00:00Z")  # fmt: skip
        return SyncResult(status, {("household", "spotify"), ("person:anna", "tmdb")})

    monkeypatch.setattr(vault, "sync", sync)
    rt.store.put("user", "olga", {"id": "olga", "name": "olga", "password": hash_password(PW),
                                  "role": "operator"})  # fmt: skip
    olga, anna = signed_in(rt, "olga", 1), signed_in(rt, "anna", 2)
    done = olga.post("/api/subscriptions/sync")
    assert done.status_code == 200, done.text
    assert done.json()["state"] == "ok" and done.json()["changed"] == 2
    assert "anna" not in done.text  # an operator learns no collection of a person
    assert anna.post("/api/subscriptions/sync").status_code == 403


async def test_entries_in_the_password_manager_show_without_values(rt, bao, monkeypatch):
    from opstend.subscriptions import vault

    await in_use(rt, bao)
    anna, carl = signed_in(rt, "anna", 1), signed_in(rt, "carl", 2)
    anna.put(
        "/api/subscriptions/mine/spotify", json={"fields": {"username": "anna", "password": ANNA}}
    )
    held = {
        ("household", "spotify"): vault.Holding(
            ("password", "username"), "2026-12-21T10:00:00.123456Z"
        ),
        ("person:anna", "spotify"): vault.Holding(("username",), "2026-12-21T09:30:00Z"),
        ("person:ben", "spotify"): vault.Holding(("password", "username"), "2026-12-20T08:00:00Z"),
        ("person:anna", "no-such-service"): vault.Holding(("token",), "2026-12-20T08:00:00Z"),
    }
    monkeypatch.setattr(vault, "holdings", lambda rt_: held)

    def rows(client, path="/api/subscriptions"):
        found = next(s for s in client.get(path).json()["services"] if s["id"] == "spotify")
        return [(h["holder"], h["found_in"], h["mine"]) for h in found["holders"]], found

    # In the order of the lookup; a person's own twice (Vaultwarden and OpenBao).
    seen, found = rows(anna)
    assert seen == [("person:anna", "vault-person", True), ("household", "vault-household", False),
                    ("person:anna", "openbao-person", True)]  # fmt: skip
    first = found["holders"][0]
    assert first["filled"] == {"username": True, "password": False}
    assert first["changed_at"] == "2026-12-21T09:30:00Z"
    assert found["holders"][1]["changed_at"] == "2026-12-21T10:00:00Z"
    # Ben's only for an administrator; Mine only one's own.
    assert ("person:ben", "vault-person", False) in rows(carl)[0]
    assert [r[1] for r in rows(anna, "/api/subscriptions/mine")[0]] == [
        "vault-person",
        "openbao-person",
    ]
    # Nothing is revealed from the password manager.
    r = carl.post("/api/subscriptions/household/spotify/reveal", json={"field": "password"})
    assert r.status_code == 404


def following(monkeypatch, answers):
    """`configure.follow_source` answering from `answers` per application, recorded."""
    from opstend.workloads import configure

    calls = []

    async def follow(rt_, workload_id, by, reason):
        if workload_id not in answers:  # an application of the seed, not of this test
            return None
        calls.append((workload_id, by, reason))
        return answers[workload_id]

    monkeypatch.setattr(configure, "follow_source", follow)
    return calls


async def test_setting_and_removing_an_entry_answers_the_jobs(rt, bao, monkeypatch):
    await in_use(rt, bao)
    rt.store.put("workload", "jelly", {"id": "jelly", "name": "Jellyfin", "state": "running",
                                       "subscriptions": {"tmdb": "person:anna"}})  # fmt: skip
    calls = following(monkeypatch, {"jelly": "job-1"})
    carl, anna = signed_in(rt, "carl", 1), signed_in(rt, "anna", 2)
    fields = {"fields": {"api_key": "made-up-tmdb-key"}}
    r = carl.put("/api/subscriptions/household/tmdb", json=fields)
    assert r.status_code == 200 and r.json()["jobs"] == ["job-1"], r.text
    assert anna.put("/api/subscriptions/mine/tmdb", json=fields).json()["jobs"] == ["job-1"]
    assert anna.delete("/api/subscriptions/mine/tmdb").json() == {"removed": True,
                                                                  "jobs": ["job-1"]}  # fmt: skip
    assert carl.delete("/api/subscriptions/household/tmdb").json()["jobs"] == ["job-1"]
    assert [(w, by) for w, by, _ in calls] == [
        ("jelly", u) for u in ("carl", "anna", "anna", "carl")
    ]
    assert "tmdb" in calls[0][2]
    # Nobody bound to it: no job.
    r = carl.put("/api/subscriptions/household/spotify",
                 json={"fields": {"username": "home", "password": "made-up"}})  # fmt: skip
    assert r.json()["jobs"] == []


async def test_reading_now_follows_what_changed(rt, bao, monkeypatch):
    from opstend.subscriptions import vault
    from opstend.subscriptions.vault.snapshot import SyncResult, VaultStatus

    await in_use(rt, bao)
    rt.store.put("workload", "jelly", {"id": "jelly", "name": "Jellyfin", "state": "running",
                                       "subscriptions": {"spotify": "household"}})  # fmt: skip
    calls = following(monkeypatch, {"jelly": "job-1"})

    async def sync(rt_):
        return SyncResult(VaultStatus(connected=True, state="ok"), {("household", "spotify")})

    monkeypatch.setattr(vault, "sync", sync)
    carl = signed_in(rt, "carl", 1)
    done = carl.post("/api/subscriptions/sync").json()
    assert (done["changed"], done["jobs"]) == (1, ["job-1"])
    assert [(w, by) for w, by, _ in calls] == [("jelly", "carl")]
