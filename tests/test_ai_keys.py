"""API keys of people: made at the gateway, never kept; they die with the membership."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from opstend import ai_keys
from opstend.workloads import emergency, panel_run
from test_directory_groups import PeopleIPA, fleet  # noqa: F401 - fixture
from test_freeipa import trust  # noqa: F401 - fixture

PASSWORD = "gateway admin password"


class Gateway:
    """The gateway's management API for person keys (the contract in the design)."""

    def __init__(self) -> None:
        self.keys: dict[str, dict] = {}
        self.seen: list[tuple[str, str]] = []
        self.down = False
        self.n = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("down")
        assert request.headers["authorization"] == f"Bearer {PASSWORD}"
        path, query = request.url.path, dict(request.url.params)
        self.seen.append((request.method, str(request.url)))
        assert path.startswith("/admin/v1/person-keys")
        if request.method == "POST":
            body = json.loads(request.content)
            self.n += 1
            key = {"id": f"k{self.n}", "person": body["person"], "name": body["name"],
                   "created": "2026-12-19T10:00:00Z", "last_used": None,
                   "requests_today": 0, "tokens_today": 0}  # fmt: skip
            self.keys[key["id"]] = key
            return httpx.Response(201, json={**key, "key": f"gwp_secret{self.n}"})
        if request.method == "GET":
            found = [k for k in self.keys.values() if query.get("person") in (None, k["person"])]
            return httpx.Response(200, json={"keys": found})
        if request.method == "DELETE":
            if "person" in query:
                gone = [i for i, k in self.keys.items() if k["person"] == query["person"]]
                for i in gone:
                    del self.keys[i]
                return httpx.Response(200, json={"revoked": len(gone)})
            self.keys.pop(path.rsplit("/", 1)[1], None)
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture
async def world(fleet, monkeypatch):  # noqa: F811
    rt, ipa = fleet
    gw = Gateway()
    monkeypatch.setattr(emergency, "transport", httpx.MockTransport(gw))
    monkeypatch.setattr(ai_keys, "gateway", lambda _rt: "gw")
    monkeypatch.setattr(emergency, "_endpoint", lambda _rt, _g: ("https://gw.test:9445", ""))
    sealed = rt.vault.seal("gw-admin", PASSWORD, label="x", owner="workload/gw")
    await rt.write({"op": "put", "kind": "secret", "id": "gw-admin", "data": sealed})
    await rt.write({"op": "put", "kind": "workload", "id": "gw", "data": {
        "id": "gw", "name": "AI gateway", "state": "running",
        "secrets": {emergency.ADMIN_ENV: "gw-admin"}}})  # fmt: skip
    ipa.users = {
        "ada": (["ai", "ipausers"], [], False),
        "boss": (["opstend-admins"], [], False),
        "nested": (["ipausers"], ["ai"], False),
        "out": (["ipausers"], [], False),
        "locked": (["ai"], [], True),
    }
    return rt, ipa, gw


def audit(rt, action):
    return [e for e in rt.audit.entries(limit=100) if e["action"] == action]


async def test_a_key_is_shown_once_and_only_its_record_is_kept(world):
    rt, _, _ = world
    made = await ai_keys.create(rt, "ada", "  Home   Assistant ", "oidc-ada")
    assert made["key"] == "gwp_secret1" and made["name"] == "Home Assistant"
    assert "gwp_" not in json.dumps(rt.store.dump())
    assert "gwp_" not in json.dumps(rt.audit.entries(limit=100))
    assert rt.store.get(ai_keys.KIND, "k1")["person"] == "ada"
    [listed] = await ai_keys.keys(rt, "ada")
    assert listed["requests_today"] == 0 and listed["created_by"] == "oidc-ada"
    assert "key" not in listed
    assert audit(rt, "ai_key.create")


@pytest.mark.parametrize("person", ["out", "locked", "ghost"])
async def test_who_is_not_allowed_gets_no_key(world, person):
    rt, _, gw = world
    with pytest.raises(ai_keys.Failed):
        await ai_keys.create(rt, person, "x", "u")
    assert gw.keys == {}


async def test_admin_groups_and_nested_groups_count(world):
    rt, _, _ = world
    from opstend.identity import oidc

    rt.store.set_meta(oidc.META, oidc.Settings(admins=["opstend-admins"]).model_dump_json())
    assert await ai_keys.member(rt, "boss") is True
    assert await ai_keys.member(rt, "nested") is True
    assert await ai_keys.member(rt, "out") is False
    assert await ai_keys.member(rt, "bad name!") is False


async def test_a_check_revokes_every_key_of_who_left_and_keeps_the_others(world):
    rt, ipa, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    await ai_keys.create(rt, "ada", "two", "u")
    await ai_keys.create(rt, "nested", "three", "u")
    ipa.users["ada"] = (["ipausers"], [], False)
    result = await ai_keys.check(rt)
    assert result["revoked"] == {"ada": 2}
    assert [k["person"] for k in gw.keys.values()] == ["nested"]
    assert {r["person"] for r in rt.store.list(ai_keys.KIND)} == {"nested"}
    [line] = audit(rt, "ai_key.revoke_person")
    assert line["detail"]["revoked"] == 2


async def test_locked_and_deleted_people_lose_their_keys(world):
    rt, ipa, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    await ai_keys.create(rt, "nested", "two", "u")
    ipa.users["ada"] = (["ai"], [], True)
    del ipa.users["nested"]
    await ai_keys.check(rt)
    assert gw.keys == {}


async def test_while_the_directory_is_away_keys_stay_and_an_incident_follows(world):
    rt, ipa, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    ipa.down = True
    start = datetime.now(UTC)
    await ai_keys.keep(rt, start)
    assert len(gw.keys) == 1
    assert ai_keys.incident(rt, start + timedelta(minutes=5)) is None
    found = ai_keys.incident(rt, start + timedelta(minutes=16))
    assert found is not None and found.id == "ai-keys-unchecked"
    ipa.down = False
    await ai_keys.keep(rt, start + timedelta(minutes=20))
    assert ai_keys.incident(rt, start + timedelta(minutes=21)) is None


async def test_checks_run_every_few_minutes_and_at_once_when_asked(world):
    rt, ipa, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    start = datetime.now(UTC)
    await ai_keys.keep(rt, start)
    ipa.users["ada"] = (["ipausers"], [], False)
    await ai_keys.keep(rt, start + timedelta(minutes=1))
    assert len(gw.keys) == 1  # not due yet
    await ai_keys.request_check(rt)
    await ai_keys.keep(rt, datetime.now(UTC))
    assert gw.keys == {}


async def test_the_regular_check_is_within_five_minutes(world):
    rt, ipa, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    start = datetime.now(UTC)
    await ai_keys.keep(rt, start)
    ipa.users["ada"] = (["ipausers"], [], False)
    await ai_keys.keep(rt, start + ai_keys.CHECK_EVERY)
    assert timedelta(minutes=5) > ai_keys.CHECK_EVERY and gw.keys == {}


async def test_a_change_through_a_people_panel_asks_for_a_check(world):
    rt, _, _ = world
    await rt.write({"op": "put", "kind": "workload", "id": "panel", "data": {
        "id": "panel", "name": "Directory panel", "uses": [{"slot": "directory"}]}})  # fmt: skip
    await rt.write({"op": "put", "kind": "workload", "id": "other", "data": {
        "id": "other", "name": "Other", "uses": []}})  # fmt: skip
    await panel_run._people_may_have_changed(rt, "other", "job-1")
    assert not rt.store.meta(ai_keys.CHECK_NOW)
    await panel_run._people_may_have_changed(rt, "panel", "job-1")
    assert rt.store.meta(ai_keys.CHECK_NOW)


async def test_removing_an_account_revokes_its_keys_at_once(world):
    rt, _, gw = world
    await ai_keys.create(rt, "ada", "one", "u")
    await ai_keys.forget_account(
        rt, {"id": "oidc-1", "source": "oidc", "directory_name": "ada"}, "boss"
    )
    assert gw.keys == {}
    # A local account has no Directory person and no keys.
    assert ai_keys.person_of({"id": "x", "name": "ada"}) is None


async def test_an_old_gateway_is_said(world, monkeypatch):
    rt, _, _ = world
    monkeypatch.setattr(
        emergency, "transport", httpx.MockTransport(lambda r: httpx.Response(404, json={}))
    )
    with pytest.raises(ai_keys.Failed, match="no person keys"):
        await ai_keys.keys(rt)


@pytest.mark.parametrize("name", ["K\N{LATIN SMALL LETTER U WITH DIAERESIS}che", "a/b", "x" * 61])
async def test_a_name_the_gateway_would_refuse_is_refused_first(world, name):
    rt, _, gw = world
    with pytest.raises(ai_keys.Failed, match="letters, digits"):
        await ai_keys.create(rt, "ada", name, "u")
    assert gw.keys == {}


def test_a_person_name_longer_than_the_gateway_takes_has_no_keys():
    assert ai_keys.person_of({"source": "oidc", "directory_name": "a" * 64}) == "a" * 64
    assert ai_keys.person_of({"source": "oidc", "directory_name": "a" * 65}) is None
