"""A person agrees before an application gets their subscription entry
(docs/design-subscriptions.md, "The person agrees"): without a yes nothing is read."""

from datetime import UTC, datetime, timedelta

import pytest

from appbao import in_use
from opstend import notify
from opstend.subscriptions import changes, lookup
from opstend.workloads import agreements, configure
from test_subscribed import client, found, install, media  # noqa: F401
from test_subscriptions_api import bao, rt, signed_in  # noqa: F401

KIND = agreements.KIND


@pytest.fixture
def anna(client, monkeypatch):  # noqa: F811
    """A second person beside the demo's own, and a lookup that counts its reads."""
    client.rt.store.put(
        "user", "anna", {"id": "anna", "role": "viewer", "source": "oidc", "directory_name": "anna"}
    )
    reads = []

    async def resolve(rt, service, holder, need=None):  # noqa: F811
        reads.append(holder)
        return await found(f"made-up-key-of-{holder}")(rt, service, holder, need)

    monkeypatch.setattr(lookup, "resolve", resolve)
    client.portal.call(agreements.settle, client.rt)
    return client, reads


def bind(c, holder="person:anna"):
    return c.post("/api/workloads/media-library/settings", json={"subscriptions": {"tmdb": holder}})


def asked(c):
    return c.rt.store.list(KIND)


def say(c, agree: bool):
    (doc,) = asked(c)
    c.portal.call(agreements.answer, c.rt, doc["id"], "anna", "anna", agree)


def test_nothing_is_read_before_the_person_agreed(anna):
    c, reads = anna
    for _ in range(2):
        r = bind(c)
        assert r.status_code == 409 and "anna has to agree" in r.json()["detail"]
    assert reads == []
    (doc,) = asked(c)  # one question, however often it is tried
    assert (doc["state"], doc["person"], doc["application"]) == ("asked", "anna", "media-library")
    ask = [e for e in c.rt.audit.entries() if e["action"] == "subscription.agreement.ask"]
    assert len(ask) == 1
    assert doc["by_name"] and doc["by"] == "demo"  # a name to read, an account to notify
    say(c, True)
    assert bind(c).status_code == 200 and reads == ["person:anna"]


def test_installing_asks_first_and_reads_nothing(anna):
    c, reads = anna
    r = install(c, subscriptions={"tmdb": "person:anna"})
    assert r.status_code == 409, r.text
    assert reads == [] and c.rt.store.get("workload", "films") is None
    say(c, True)
    assert install(c, subscriptions={"tmdb": "person:anna"}).status_code == 200


def test_ones_own_entry_and_the_households_ask_nobody(anna):
    c, reads = anna
    assert bind(c, "person:demo").status_code == 200
    assert [(d["person"], d["how"]) for d in asked(c)] == [("demo", "own")]
    assert reads == ["person:demo"]
    args = ("media-library", media(c).adapter, "tmdb", "household")
    assert agreements.allowed(c.rt.store, *args)


def test_a_no_is_not_asked_again_at_once(anna):
    c, reads = anna
    bind(c)
    say(c, False)
    r = bind(c)
    assert r.status_code == 409 and "did not agree" in r.json()["detail"]
    assert asked(c)[0]["state"] == "declined" and reads == []
    then = datetime.now(UTC) - agreements.COOLDOWN - timedelta(minutes=1)
    c.rt.store.put(KIND, asked(c)[0]["id"], {**asked(c)[0], "answered_at": then.isoformat()})
    assert "has to agree" in bind(c).json()["detail"] and asked(c)[0]["state"] == "asked"


def test_a_binding_without_a_yes_is_neither_followed_nor_shown_a_value(anna):
    c, reads = anna
    w = c.rt.store.get("workload", "media-library")
    c.rt.store.put("workload", w["id"], {**w, "subscriptions": {"tmdb": "person:anna"}})
    assert c.portal.call(configure.follow_source, c.rt, w["id"], "system", "test") is None
    c.portal.call(changes.source_changed, c.rt, "person:anna", "tmdb", "anna", "test")
    r = c.get(f"/api/workloads/{w['id']}/config")
    assert "has not agreed" in r.text and reads == []
    # Choosing the same again asks: the entry would be read again.
    assert bind(c).status_code == 409 and reads == []


def test_bindings_from_before_the_rule_go_on(client):  # noqa: F811
    w = client.rt.store.get("workload", "media-library")
    client.rt.store.put("workload", w["id"], {**w, "subscriptions": {"tmdb": "person:anna"}})
    client.rt.store.set_meta(agreements.SINCE, "")
    client.portal.call(agreements.settle, client.rt)
    adapter = media(client).adapter
    assert agreements.allowed(client.rt.store, w["id"], adapter, "tmdb", "person:anna")


def test_a_new_application_under_an_old_name_inherits_nothing(anna):
    c, _ = anna
    bind(c)
    say(c, True)
    assert bind(c).status_code == 200
    w = c.rt.store.get("workload", "media-library")
    c.rt.store.put("workload", w["id"], {**w, "subscriptions": {"tmdb": "person:anna"}})
    c.portal.call(agreements.settle, c.rt)
    adapter = media(c).adapter
    args = (c.rt.store, "media-library", adapter, "tmdb", "person:anna")
    assert not agreements.allowed(c.rt.store, "media-library", "another", "tmdb", "person:anna")
    w = c.rt.store.get("workload", "media-library")
    c.rt.store.put("workload", w["id"], {**w, "state": "removed"})
    assert not agreements.allowed(*args)
    c.portal.call(agreements.settle, c.rt)
    assert asked(c) == []


def test_switched_off_it_reads_as_before(anna):
    c, reads = anna
    c.rt.store.set_meta(agreements.SWITCH, "no")
    assert bind(c).status_code == 200 and reads == ["person:anna"]
    assert asked(c)[0]["how"] == "off"


async def test_only_the_person_answers_on_their_page(rt, bao):  # noqa: F811
    await in_use(rt, bao)
    agreements_doc = {
        "id": "anna:films:tmdb", "person": "anna", "application": "films", "adapter": "m",
        "service": "tmdb", "service_name": "TMDB", "state": "asked", "how": "asked", "name": "Films", "by": "oidc-1", "by_name": "carl",
        "asked_at": datetime.now(UTC).isoformat(), "answered_at": "", "installed": False,
    }  # fmt: skip
    rt.store.put(KIND, agreements_doc["id"], agreements_doc)
    carl, anna_in = signed_in(rt, "carl", 1), signed_in(rt, "anna", 2)
    path = f"/api/subscriptions/agreements/{agreements_doc['id']}"
    assert carl.post(path, json={"agree": True}).status_code == 404  # not an administrator's
    mine = anna_in.get("/api/subscriptions/mine").json()["agreements"]
    assert [(a["name"], a["state"], a["by_name"]) for a in mine] == [("Films", "asked", "carl")]
    assert anna_in.post(path, json={"agree": True}).json()["state"] == "agreed"
    assert anna_in.post(path, json={"agree": False}).status_code == 404  # answered once


async def test_only_the_persons_own_account_answers(rt, bao):  # noqa: F811
    await in_use(rt, bao)
    doc = agreements._record("anna", "films", "m", "tmdb", "asked", "asked", name="Films")
    rt.store.put(KIND, doc["id"], doc)
    # The name an account shows in OpsTend gives it nothing.
    rt.store.put("user", "ben", {**rt.store.get("user", "ben"), "name": "anna", "role": "admin"})
    for who, n, status in (("boss", 3, 409), ("ben", 4, 404)):
        client_ = signed_in(rt, who, n)
        r = client_.post(f"/api/subscriptions/agreements/{doc['id']}", json={"agree": True})
        assert r.status_code == status, (who, r.text)
    assert rt.store.get(KIND, doc["id"])["state"] == "asked"


def test_the_question_and_the_answer_reach_who_they_are_for(anna):
    c, _ = anna
    bind(c)

    def told():
        now = datetime.now(UTC)
        whose = {"anna": agreements.accounts(c.rt.store, "anna")}
        return [(i.person, i.title) for i in notify.agreement_items(asked(c), whose, "en", now)]

    assert told() == [("anna", "May Media library use your The Movie Database (TMDB) entry?")]
    whose = {"anna": ["anna"]}
    (item,) = notify.agreement_items(asked(c), whose, "en", datetime.now(UTC))
    assert "in its sandbox and in operation" in item.detail
    say(c, False)
    ((person, title),) = told()
    assert person == "demo" and title.startswith("anna did not agree")


def test_a_sandbox_shares_the_yes_of_its_application_and_ends_it_with_it(anna):
    c, _ = anna
    assert install(c, subscriptions={"tmdb": "person:anna"}).status_code == 409
    say(c, True)
    assert install(c, subscriptions={"tmdb": "person:anna"}).status_code == 200
    sandbox = c.rt.store.get("workload", "films-sbx")
    assert sandbox["sandbox_of"] == "films"
    args = (c.rt.store, "films-sbx", sandbox["adapter"], "tmdb", "person:anna")
    c.portal.call(agreements.settle, c.rt)
    assert agreements.allowed(*args) and asked(c)[0]["installed"]
    # One yes for both, and the question says so (`notify.agreement_items`).
    assert agreements.allowed(c.rt.store, "films", sandbox["adapter"], "tmdb", "person:anna")
    c.rt.store.put("workload", "films-sbx", {**sandbox, "state": "removed"})
    c.portal.call(agreements.settle, c.rt)
    assert asked(c) == []
    assert install(c, subscriptions={"tmdb": "person:anna"}).status_code == 409
