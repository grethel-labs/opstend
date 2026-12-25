"""Subscriptions through Zorec and the MCP server (#577): no value goes through a model,
and a person's own entry is bound only by a person pressing a button. Values made up."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from opstend.ai_tools import bridge, catalog
from opstend.api.app import build_app
from opstend.api.auth import Role, Session
from opstend.config import Config
from opstend.i18n import translate
from opstend.runtime import Runtime
from opstend.subscriptions import changes, lookup, store
from opstend.workloads import subscribed
from opstend.zorec import toolbox as zorec_toolbox
from opstend.zorec.page import Page
from test_ai_tools import Mcp, access
from test_subscribed import NEW, found, operator

OWN = "demo-own-entry-not-real"


@pytest.fixture
def client(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        monkeypatch.setattr(subscribed, "people", lambda _rt: {"olga", "anna"})
        monkeypatch.setattr(lookup, "resolve", found())
        # The demo's media library comes bound to the household; here it starts typed.
        w = rt.store.get("workload", "media-library")
        rt.store.put("workload", "media-library", {**w, "subscriptions": {}})
        yield c


def zorec(user: str, role: Role = Role.OPERATOR) -> Session:
    return Session("", f"zorec:{user}", user, role, "", 0, lang="en", ai=True)


def call(client, session: Session, name: str, /, **arguments):
    return asyncio.run(bridge.call(client.app, session, catalog.BY_NAME[name], arguments, "en"))


def bind(holder: str) -> dict:
    return {"id": "media-library", "subscriptions": {"tmdb": holder}}


def test_the_list_says_only_whether_there_is_an_entry_of_your_own(client):
    operator(client, directory="olga")
    client.portal.call(store.put, client.rt, "person:olga", "spotify", {"password": OWN}, "olga")
    mcp = call(client, Session("", "ai:x", "x", Role.OPERATOR, "", 0, lang="en", ai=True),
               "list_subscriptions", search="spotify")  # fmt: skip
    mine = call(client, zorec("olga"), "list_subscriptions", search="spotify")
    assert mine["services"][0]["own_entry"] is True
    assert mcp["services"][0]["own_entry"] is False
    for answer in (mcp, mine):
        assert OWN not in json.dumps(answer)
        assert "person:olga" not in json.dumps(answer["services"][0]["holders"])


def test_a_household_binding_is_a_job_that_waits_and_holds_no_value(client):
    failed, text, got = Mcp(client, access(client)).call(
        "prepare_subscription_binding", **bind("household")
    )
    assert not failed, text
    assert got["result"]["state"] == "awaiting_approval" and NEW not in text
    assert "household" in got["result"]["reason"]
    noted = [e for e in client.rt.audit.entries() if e["action"] == "ai.tool"]
    assert NEW not in json.dumps(noted)


@pytest.mark.parametrize("role", ["operator", "viewer"])
def test_a_model_cannot_bind_a_persons_entry_itself(client, role):
    olga = operator(client, directory="olga")  # noqa: F841 - her account must exist
    jobs = len(client.rt.engine.list())
    for session in (zorec("olga"), Session("", "ai:x", "x", Role.ADMIN, "", 0, lang="en", ai=True)):
        for holder in ("person:olga", "person:anna"):
            with pytest.raises(bridge.ToolError, match="press the button"):
                call(client, session, "prepare_subscription_binding", **bind(holder))
    assert len(client.rt.engine.list()) == jobs


def test_the_persons_button_binds_their_own_entry_and_says_whose(client):
    olga = operator(client, directory="olga")
    r = olga.post("/api/zorec/prepare",
                  json={"tool": "prepare_subscription_binding", "arguments": bind("person:olga")})  # fmt: skip
    assert r.status_code == 200, r.text
    assert "olga" in r.json()["reason"] and "Media library" in r.json()["reason"]
    other = olga.post("/api/zorec/prepare",
                      json={"tool": "prepare_subscription_binding", "arguments": bind("person:anna")})  # fmt: skip
    assert other.status_code == 409 and "Only an administrator or anna" in other.text


def test_a_model_cannot_hand_over_a_password_as_a_setting(client):
    typed = {"id": "media-library", "settings": {"tmdb_key": "demo-typed-not-real"}}
    for session in (
        zorec("demo"),
        Session("", "ai:x", "x", Role.OPERATOR, "", 0, lang="en", ai=True),
    ):
        with pytest.raises(bridge.ToolError, match="on its page"):
            call(client, session, "prepare_application_settings", **typed)
    # The person's button carries arguments of the model: the same refusal.
    r = client.post("/api/zorec/prepare",
                    json={"tool": "prepare_application_settings", "arguments": typed})  # fmt: skip
    assert r.status_code == 409 and "on its page" in r.text
    # A person's own automation keeps what it can do today.
    api = access(client, "script", kind="api")
    bare = TestClient(client.app)
    r = bare.post("/api/workloads/media-library/settings", json={"settings": typed["settings"]},
                  headers={"authorization": f"Bearer {api}"})  # fmt: skip
    assert r.status_code == 200, r.text


def test_installing_takes_no_secret_and_waits_for_a_person(client):
    arguments = {"adapter": "media-library", "id": "films", "name": "Films",
                 "subscriptions": {"tmdb": "household"},
                 "settings": {"mail_password": "demo-mail-not-real"}}  # fmt: skip
    mcp = Mcp(client, access(client))
    failed, text, _ = mcp.call("prepare_application_install", **arguments)
    assert failed and "on its page" in text
    schema = mcp.tools()["prepare_application_install"]["inputSchema"]["properties"]
    assert not {"secrets", "environment", "network", "devices", "connections"} & set(schema)
    failed, text, got = mcp.call("prepare_application_install",
                                 adapter="uptime-kuma", id="watch", name="Watch")  # fmt: skip
    assert not failed, text
    assert got["result"]["state"] == "awaiting_approval"
    assert client.rt.store.get("workload", "watch-sbx")["environment"] == "sandbox"


def test_following_and_disconnecting_are_jobs(client, monkeypatch):
    mcp = Mcp(client, access(client))
    failed, text, _ = mcp.call("prepare_subscription_follow", id="media-library")
    assert failed and "nothing to take over" in text  # nothing is bound yet
    w = client.rt.store.get("workload", "media-library")
    client.rt.store.put("workload", "media-library", {**w, "subscriptions": {"tmdb": "household"}})
    failed, text, got = mcp.call("prepare_subscription_follow", id="media-library")
    assert not failed, text
    assert NEW not in text
    job = client.get(f"/api/jobs/{got['result']['job']}").json()["job"]
    assert job["state"] == "awaiting_approval"
    assert "AI tool" in job["reason"] and "application's page" not in job["reason"]
    # Disconnecting is an administrator's: a model's session never has that role.
    assert "prepare_password_manager_disconnect" not in mcp.tools()
    r = client.post("/api/zorec/prepare",
                    json={"tool": "prepare_password_manager_disconnect", "arguments": {}})  # fmt: skip
    assert r.status_code == 200, r.text
    assert client.get(f"/api/jobs/{r.json()['job']}").json()["job"]["state"] == "awaiting_approval"
    olga = operator(client)
    r = olga.post("/api/zorec/prepare",
                  json={"tool": "prepare_password_manager_disconnect", "arguments": {}})  # fmt: skip
    assert r.status_code == 403


def test_reading_the_password_manager_is_braked_for_models_only(client, monkeypatch):
    reads = []
    real = changes.synced

    async def synced(rt, by):
        reads.append(by)
        return await real(rt, by)

    monkeypatch.setattr(changes, "synced", synced)
    mcp = Mcp(client, access(client))
    for _ in range(3):
        failed, text, got = mcp.call("read_password_manager_now")
        assert not failed, text
        assert got["result"]["jobs"] == []
    assert len(reads) == 1
    client.post("/api/subscriptions/sync", json={})
    client.post("/api/subscriptions/sync", json={})
    assert len(reads) == 3


def test_the_button_says_whose_entry_goes_where(client):
    operator(client, directory="olga")
    person = Session("", "olga", "olga", Role.OPERATOR, "", 0, lang="en")
    tools = zorec_toolbox.Toolbox(client.app, person, client.rt.audit.record)
    collected = zorec_toolbox.Collected()
    local = {x.spec.name: x for x in zorec_toolbox.offers(tools, collected)}
    asyncio.run(local["prepare_subscription_binding"].run(dict(bind("person:olga"))))
    asyncio.run(local["prepare_application_install"].run(
        {"adapter": "media-library", "id": "films", "name": "Films",
         "subscriptions": {"tmdb": "household"},
         "settings": {"admin_email": "anna@example.org"}}))  # fmt: skip
    first, second = (offer["preview"] for offer in collected.offers)
    assert "olga" in first and "Media library" in first and "TMDB" in first
    assert "household" in second and "Films" in second


def test_zorec_opens_the_page_for_what_a_person_types():
    def guide(admin: bool):
        collected = zorec_toolbox.Collected()
        kinds = ("navigate", "highlight", "invoke")
        tools = zorec_toolbox.app_tools(collected, kinds, page=Page.read(None), admin=admin)
        return collected, {x.spec.name: x for x in tools}["guide_subscriptions"]

    collected, tool = guide(admin=False)
    said = asyncio.run(tool.run({"what": "entry", "service": "tmdb", "whose": "mine"}))
    assert "Never ask for a password" in said
    assert [u["target"] for u in collected.ui] == [
        "#/subscriptions/mine",
        "subscriptions/search",
        "subscriptions/tiles/tmdb",
    ]
    with pytest.raises(bridge.ToolError, match="administrator"):
        asyncio.run(tool.run({"what": "password_manager"}))
    collected, tool = guide(admin=True)
    asyncio.run(tool.run({"what": "password_manager"}))
    assert [u["target"] for u in collected.ui] == ["#/subscriptions", "subscriptions/vault"]


def test_the_reason_of_an_installation_a_model_prepared_reads_in_the_readers_language(client):
    failed, text, got = Mcp(client, access(client)).call(
        "prepare_application_install", adapter="uptime-kuma", id="watch", name="Watch"
    )
    assert not failed, text
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    seen = client.get(f"/api/jobs/{got['result']['id']}")
    reason = seen.json()["job"]["reason"]
    assert "network" not in reason.lower() and "Netz" in reason, reason


def test_no_tool_that_binds_answers_with_a_value_of_the_entry(client, monkeypatch):
    async def resolve(rt, service, holder, need=None, also=()):
        values = {"username": "demo-account-not-real", "password": "demo-pass-not-real"}
        return lookup.Found(fields=values, found_in="openbao-household")

    monkeypatch.setattr(lookup, "resolve", resolve)
    mcp = Mcp(client, access(client))
    w = client.rt.store.get("workload", "media-library")
    failed, text, got = mcp.call("prepare_subscription_binding", **bind("household"))
    assert not failed, text
    assert "params" not in got["result"]["steps"][0] and got["result"]["id"], w


def test_the_reason_keeps_the_full_stop_after_an_allowlist(client):
    assert client.put("/api/session/lang", json={"lang": "de"}).status_code == 200
    r = client.post("/api/workloads", json={
        "adapter": "uptime-kuma", "id": "watch", "name": "Watch", "environment": "production",
        "network": {"egress": "allowlist", "egress_hosts": ["api.example.org"]},
    })  # fmt: skip
    assert r.status_code == 200, r.text
    reason = client.get(f"/api/jobs/{r.json()['id']}").json()["job"]["reason"]
    said = translate("Internet only for: {hosts}", "de").format(hosts="api.example.org")
    assert f"{said}." in reason, reason


def test_zorec_offers_no_button_for_an_installation_with_a_secret_in_it(client):
    person = Session("", "demo", "Demo", Role.OPERATOR, "", 0, lang="en")
    tools = zorec_toolbox.Toolbox(client.app, person, client.rt.audit.record)
    collected = zorec_toolbox.Collected()
    local = {x.spec.name: x for x in zorec_toolbox.offers(tools, collected)}
    with pytest.raises(bridge.ToolError, match="on its page"):
        asyncio.run(local["prepare_application_install"].run(
            {"adapter": "media-library", "id": "films", "name": "Films",
             "settings": {"admin_email": "anna@example.org",
                          "mail_password": "demo-mail-not-real"}}))  # fmt: skip
    assert collected.offers == []
