"""The user name of a person's subscription is kept like a secret (#576), that of the
household's entry is a plain setting; and an application keeps its values while the
password manager lacks something (#616). Every value here is made up."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

from __future__ import annotations

import base64
import json

import pytest

from opstend.subscriptions import changes, lookup, store, vault
from opstend.subscriptions.vault import client as vault_client
from opstend.subscriptions.vault import setup, snapshot
from opstend.workloads import apply_settings, configure, redefine, subscribed
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload
from test_subscribed import approve, client, operator  # noqa: F401 - the fixture
from vaultfake import ANNA, ORG, contents, item, sealed

PLAYER = {
    "id": "player", "name": "Player", "version": "1.0.0", "description": "Made up", "status": "curated",
    "services": [{"name": "app", "image": "docker.io/library/player:1.0.0"}],
    "settings": [
        {"name": "title", "label": "Title", "default": "Music", "env": "TITLE"},
        {"name": "netflix_user", "label": "User name", "env": "NETFLIX_USER", "required": True,
         "subscription": {"service": "netflix", "field": "username"}},
        {"name": "netflix_password", "label": "Password", "env": "NETFLIX_PASSWORD",
         "subscription": {"service": "netflix", "field": "password"}},
        {"name": "login", "label": "Login", "type": "secret", "env": "LOGIN",
         "template": "{netflix_user}:{netflix_password}"},
    ],
}  # fmt: skip
NAMES = {"household": "family-made-up", "person:demo": "demo-person-made-up"}
APP = "tunes-sbx"


def entries(names=NAMES):
    """The lookup, answering each holder's entry."""

    async def resolve(rt, service, holder, need=None, also=()):
        where = "openbao-household" if holder == "household" else "openbao-person"
        fields = {"username": names[holder], "password": f"{names[holder]}-password"}
        return lookup.Found({n: fields[n] for n in [*(need or fields), *also]}, where)

    return resolve


@pytest.fixture
def player(client, monkeypatch):
    client.rt.store.put("adapter", "player", Adapter.model_validate(PLAYER).model_dump(mode="json"))
    monkeypatch.setattr(lookup, "resolve", entries())
    return client


def installed(c, holder: str, **more):
    body = {"adapter": "player", "id": "tunes", "name": "Tunes",
            "subscriptions": {"netflix": holder}, **more}  # fmt: skip
    assert c.post("/api/workloads/preview", json=body).status_code == 200
    r = c.post("/api/workloads", json=body)
    assert r.status_code == 200, r.text
    # In operation, not the sandbox it was tried in: only such an application is changed.
    in_use = {"state": "running", "environment": "production"}
    c.rt.store.put("workload", APP, {**c.rt.store.get("workload", APP), **in_use})
    return r


def app(c) -> Workload:
    return Workload.model_validate(c.rt.store.get("workload", APP))


def row(c, name: str = "netflix_user") -> dict:
    blocks = c.get(f"/api/workloads/{APP}/config").json()["blocks"]
    return next(i for b in blocks for i in b["items"] if i["name"] == name)


def everything_kept(c) -> str:
    """The records and jobs a reader could find a value in; secrets are sealed in them."""
    jobs = [j.model_dump(mode="json") for j in c.rt.engine.list()]
    return json.dumps([c.rt.store.get("workload", APP), jobs, c.rt.audit.entries()], default=str)


def given(c, env: str) -> str:
    """What the container is given for a variable, read as OpsTend's nodes do."""
    w = app(c)
    found = next(e for e in w.services[0].env if e.name == env)
    return c.rt.vault.reveal(w.secrets[env]) if found.secret else str(found.value)


def change(c, **body) -> dict:
    r = c.post(f"/api/workloads/{APP}/settings", json=body)
    assert r.status_code == 200, r.text
    assert approve(c, r.json()) == "succeeded"
    return r.json()


def test_a_persons_user_name_is_in_no_job_and_no_record(player):
    r = installed(player, "person:demo")
    name = NAMES["person:demo"]
    assert name not in r.text and name not in everything_kept(player)
    assert given(player, "NETFLIX_USER") == name
    assert given(player, "LOGIN") == f"{name}:{name}-password"
    source = player.rt.store.get("secret", app(player).secrets["NETFLIX_USER"])["source"]
    assert source["holder"] == "person:demo" and source["field"] == "username"
    # The definition stays as its author wrote it: its version is compared with the catalog's.
    kept = {s["name"]: s["type"] for s in app(player).definition["settings"]}
    assert kept["netflix_user"] == "string"


def test_only_the_person_sees_their_user_name_on_the_tab(player):
    installed(player, "person:demo")
    assert row(player)["value"] == NAMES["person:demo"]  # the demo's account is that person
    olga = operator(player, directory="olga")
    seen = olga.get(f"/api/workloads/{APP}/config")
    assert NAMES["person:demo"] not in seen.text
    item_ = next(
        i for b in seen.json()["blocks"] for i in b["items"] if i["name"] == "netflix_user"
    )
    assert (item_["value"], item_["set"], item_["type"]) == (None, True, "secret")
    assert item_["subscription"]["state"] is None, "held and unchanged"
    assert NAMES["person:demo"] not in olga.get(f"/api/workloads/{APP}").text


def test_the_households_user_name_stays_visible(player):
    installed(player, "household")
    assert app(player).settings["netflix_user"] == NAMES["household"]
    olga = operator(player)
    blocks = olga.get(f"/api/workloads/{APP}/config").json()["blocks"]
    item_ = next(i for b in blocks for i in b["items"] if i["name"] == "netflix_user")
    assert (item_["value"], item_["type"]) == (NAMES["household"], "string")


def test_the_name_follows_the_binding_there_and_back(player):
    installed(player, "household")
    job = change(player, subscriptions={"netflix": "person:demo"})
    assert set(job["steps"][0]["params"]["secrets"]) == {
        "netflix_user",
        "netflix_password",
        "login",
    }
    assert NAMES["person:demo"] not in everything_kept(player)
    assert "netflix_user" not in app(player).settings
    assert given(player, "NETFLIX_USER") == NAMES["person:demo"]
    change(player, subscriptions={"netflix": "household"})
    assert app(player).settings["netflix_user"] == NAMES["household"]
    assert "NETFLIX_USER" not in app(player).secrets
    assert given(player, "NETFLIX_USER") == NAMES["household"]
    assert given(player, "LOGIN").startswith(NAMES["household"])


def test_choosing_typed_does_not_show_the_persons_name(player):
    installed(player, "person:demo")
    change(player, subscriptions={"netflix": "typed"})
    assert row(player)["value"] is None and row(player)["set"]
    assert NAMES["person:demo"] not in everything_kept(player)
    change(player, settings={"netflix_user": "typed-made-up"})
    assert given(player, "NETFLIX_USER") == "typed-made-up"
    assert given(player, "LOGIN").startswith("typed-made-up:")


def test_a_changed_entry_is_followed_without_its_name(player, monkeypatch):
    installed(player, "person:demo")
    follow = (configure.follow_source, player.rt, APP, "system", "It changed.")
    assert player.portal.call(*follow) is None
    monkeypatch.setattr(lookup, "resolve", entries({"person:demo": "renamed-made-up"}))
    job = player.get(f"/api/jobs/{player.portal.call(*follow)}").json()["job"]
    assert job["steps"][0]["params"]["settings"] == {}
    assert job["reason"].startswith("It changed. The new value for Netflix comes from OpenBao")
    assert "renamed-made-up" not in everything_kept(player)
    assert approve(player, job) == "succeeded"
    assert given(player, "NETFLIX_USER") == "renamed-made-up"


def as_before_576(c) -> None:
    """The record as an earlier version of OpsTend wrote it: the name in the clear."""
    installed(c, "person:demo")
    doc = c.rt.store.get("workload", APP)
    doc["secrets"].pop("NETFLIX_USER")
    doc["settings"]["netflix_user"] = NAMES["person:demo"]
    env = doc["services"][0]["env"]
    env[:] = [e for e in env if e["name"] != "NETFLIX_USER"]
    env.append({"name": "NETFLIX_USER", "value": NAMES["person:demo"]})
    c.rt.store.put("workload", APP, doc)


def test_a_name_stored_in_the_clear_moves_with_the_next_change(player):
    as_before_576(player)
    olga = operator(player)
    seen = olga.get(f"/api/workloads/{APP}/config")
    assert NAMES["person:demo"] not in seen.text and row(player)["set"]
    assert row(player)["subscription"]["state"] is None
    # Nothing would change: no job only for this.
    assert player.post(f"/api/workloads/{APP}/settings", json={}).status_code == 409
    change(player, settings={"title": "Songs"})
    assert NAMES["person:demo"] not in everything_kept(player)
    assert given(player, "NETFLIX_USER") == NAMES["person:demo"]


def test_a_name_stored_in_the_clear_can_give_way_to_the_households(player, monkeypatch):
    monkeypatch.setitem(NAMES, "household", NAMES["person:demo"])  # even when it is the same
    as_before_576(player)
    change(player, subscriptions={"netflix": "household"})
    assert row(player)["value"] == NAMES["household"] and row(player)["type"] == "string"


def test_an_adapter_update_keeps_the_name_a_secret(player):
    newer = Adapter.model_validate({**PLAYER, "version": "1.1.0"})
    for prepare in (lambda c: installed(c, "person:demo"), as_before_576):
        prepare(player)
        w = app(player)
        target, notes = redefine.rebuilt(w, newer, redefine.stored(w))
        assert notes.missing == [] and NAMES["person:demo"] not in target.model_dump_json()
        assert "NETFLIX_USER" in target.secrets
        kept = {s["name"]: s["type"] for s in target.definition["settings"]}
        assert kept["netflix_user"] == "string"
        player.rt.store.delete("workload", APP)


async def test_an_update_seals_a_name_stored_in_the_clear(player):
    from opstend.workloads.update_ops import UpdateOps

    as_before_576(player)
    w, newer = app(player), Adapter.model_validate({**PLAYER, "version": "1.1.0"})
    ops = UpdateOps.__new__(UpdateOps)

    async def write(op):
        player.rt.store.put(op["kind"], op["id"], op["data"])

    ops.vault, ops.write = player.rt.vault, write
    made = await ops._new_secrets(w, newer, redefine.stored(w), {})
    assert list(made) == ["netflix_user"]
    assert player.rt.vault.reveal(made["netflix_user"]) == NAMES["person:demo"]


def test_an_action_gets_the_sealed_name(player):
    installed(player, "person:demo")
    setting = next(s for s in redefine.stored(app(player)).settings if s.name == "netflix_user")
    assert setting.type == "secret"
    assert apply_settings._held(app(player), setting) == app(player).secrets["NETFLIX_USER"]


def test_a_name_that_goes_into_a_file_is_not_taken_from_a_person(player):
    spec = {
        **PLAYER,
        "files": [{"service": "app", "path": "/etc/p", "content": "u={netflix_user}"}],
    }
    player.rt.store.put("adapter", "player", Adapter.model_validate(spec).model_dump(mode="json"))
    body = {"adapter": "player", "id": "tunes", "name": "Tunes"}
    r = player.post("/api/workloads", json={**body, "subscriptions": {"netflix": "person:demo"}})
    assert r.status_code == 422 and "configuration file" in r.text
    installed(player, "household")
    assert app(player).files[0]["content"] == f"u={NAMES['household']}"


# -- #616: the order of the final test ---------------------------------------------------


@pytest.fixture
def with_vault(player, monkeypatch):
    """The demo fleet with a connected password manager whose answer the test sets."""
    monkeypatch.undo()  # the real lookup
    player.rt.store.set_meta(
        setup.META, json.dumps({"organisation": "OpsTend", "organisation_id": ORG})
    )
    answer = {"now": contents(item(1), item(2, collection=ANNA))}

    async def credentials(rt):
        return object()

    async def read(rt, workload, organisation, creds):
        key = bytes(32)
        return vault_client._parse(sealed(base64.b64encode(key).decode(), answer["now"]), key)

    monkeypatch.setattr(vault_client, "provider", lambda rt: object())
    monkeypatch.setattr(setup, "credentials", credentials)
    monkeypatch.setattr(vault_client, "read", read)
    monkeypatch.setattr(subscribed, "people", lambda rt: {"anna", "demo"})
    player.portal.call(vault.sync, player.rt)
    return player, answer


@pytest.mark.parametrize("holder", ["household", "person:anna"])
def test_a_password_manager_in_setup_changes_no_application(with_vault, holder):
    c, answer = with_vault
    older = {"username": "older-made-up", "password": "older-made-up-password"}
    c.portal.call(store.put, c.rt, "household", "netflix", older, "ada")
    installed(c, holder)
    held = given(c, "NETFLIX_USER"), given(c, "NETFLIX_PASSWORD")
    assert held[0].startswith("made-up-value-user")
    jobs = len(c.rt.engine.list())
    lost = contents()
    lost["collections"] = []
    before, answer["now"] = answer["now"], lost
    found, made = c.portal.call(changes.synced, c.rt, "system")
    assert (found.status.state, found.changed, made) == ("setup", set(), [])
    # An entry changed on the page meanwhile proposes no switch to OpenBao either.
    r = c.put("/api/subscriptions/household/netflix", json={"fields": {"username": "newer"}})
    assert r.status_code == 200 and r.json()["jobs"] == []
    assert len(c.rt.engine.list()) == jobs
    sub = row(c)["subscription"]
    assert sub["state"] == "unreadable" and "what is missing" in sub["note"]
    answer["now"] = before
    found, made = c.portal.call(changes.synced, c.rt, "system")
    assert (found.status.state, found.changed, made) == ("ok", set(), [])
    assert (given(c, "NETFLIX_USER"), given(c, "NETFLIX_PASSWORD")) == held


def test_the_reason_says_where_the_new_value_comes_from(with_vault):
    c, answer = with_vault
    older = {"username": "older-made-up", "password": "older-made-up-password"}
    c.portal.call(store.put, c.rt, "household", "netflix", older, "ada")
    installed(c, "household")
    answer["now"] = contents()  # the collections are there, the entry really is gone
    found, made = c.portal.call(changes.synced, c.rt, "system")
    assert found.changed >= {("household", "netflix")} and len(made) == 1
    reason = c.get(f"/api/jobs/{made[0]}").json()["job"]["reason"]
    assert "comes from OpenBao, the household's entry" in reason
    assert snapshot.held(c.rt).complete
