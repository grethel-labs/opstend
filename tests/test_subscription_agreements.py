"""A person agrees before an application gets their subscription entry
(docs/design-subscriptions.md, "The person agrees"): without a yes nothing is read."""

from datetime import UTC, datetime, timedelta

import pytest

from appbao import in_use
from opstend import notify
from opstend.core.jobs import Job, JobError, Step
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


def using(c, holder):
    """The application in operation takes its key from this entry."""
    w = c.rt.store.get("workload", "media-library")
    c.rt.store.put("workload", w["id"], {**w, "subscriptions": {"tmdb": holder}})


def test_a_yes_can_be_taken_back_and_nothing_new_is_read_after_it(anna):
    c, reads = anna
    bind(c)
    say(c, True)
    waiting = bind(c).json()["id"]
    using(c, "person:anna")
    (doc,) = asked(c)
    before = media(c).model_dump()
    with pytest.raises(KeyError):  # nobody takes back another person's yes
        c.portal.call(agreements.withdraw, c.rt, doc["id"], "carl", "carl")
    done = c.portal.call(agreements.withdraw, c.rt, doc["id"], "anna", "anna")
    assert (done["state"], done["how"]) == ("declined", "withdrawn")
    args = ("media-library", media(c).adapter, "tmdb", "person:anna")
    assert not agreements.allowed(c.rt.store, *args)
    assert c.rt.engine.get(waiting).state == "cancelled"  # it would have brought the value
    reads.clear()
    assert c.portal.call(configure.follow_source, c.rt, "media-library", "system", "test") is None
    assert reads == [] and media(c).model_dump() == before  # it keeps what it has
    with pytest.raises(KeyError):
        c.portal.call(agreements.withdraw, c.rt, doc["id"], "anna", "anna")


def test_a_job_that_would_bring_a_new_value_goes_with_the_yes(anna):
    c, _ = anna
    bind(c, "person:demo")
    (doc,) = asked(c)
    taken = {"workload": "media-library", "settings": {}, "secrets": {},
             "sources": {"tmdb": {"holder": "person:demo", "found_in": "openbao"}}}  # fmt: skip
    step = Step(action="workload.configure", params=taken)
    new = Job(title="new value", category="deploy", target="workload/media-library",
              steps=[step], requested_by="system")  # fmt: skip
    job = c.portal.call(c.rt.engine.preview, new)
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={})
    assert r.status_code == 200, r.text
    assert c.rt.engine.get(job.id).state == "cancelled"
    assert r.json()["job"] is None


def test_taking_the_value_out_of_the_application_is_a_job_a_person_approves(anna):
    c, _ = anna
    bind(c, "person:demo")
    using(c, "person:demo")
    (doc,) = asked(c)
    (mine,) = c.get("/api/subscriptions/mine").json()["agreements"]
    assert mine["removable"] and mine["can_take_back"]
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={"remove": True})
    job = c.rt.engine.get(r.json()["job"])
    assert job.state == "awaiting_approval"
    params = job.steps[0].params
    assert params["removed"] == ["tmdb_key"] and params["settings"] == {"tmdb_key": ""}
    assert params["subscriptions"] == {"tmdb": "typed"}
    title = str(job.title)
    assert "because demo took back their yes" in title and "does not hold it" not in title
    assert "The Movie Database (TMDB)" in title and "tmdb," not in title
    why = str(job.reason)
    assert why.startswith("demo took back their yes")
    assert "no longer has the value" in why and "The Movie Database (TMDB)" in why
    # Until the job ran, the application still has the value, and the page says so.
    (left,) = c.get("/api/subscriptions/mine").json()["agreements"]
    assert (left["state"], left["how"]) == ("declined", "withdrawn")


def test_the_question_switched_off_leaves_nothing_to_take_back(anna):
    c, _ = anna
    bind(c, "person:demo")
    (doc,) = asked(c)
    c.rt.store.set_meta(agreements.SWITCH, "no")
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={})
    assert r.status_code == 409


def test_a_first_installation_that_waits_goes_with_the_yes(anna):
    c, _ = anna
    assert install(c, subscriptions={"tmdb": "person:anna"}).status_code == 409
    say(c, True)
    job = install(c, subscriptions={"tmdb": "person:anna"}).json()["id"]
    assert c.rt.engine.get(job).state == "awaiting_approval"
    (doc,) = asked(c)
    c.portal.call(agreements.withdraw, c.rt, doc["id"], "anna", "anna")
    assert c.rt.engine.get(job).state == "cancelled"


def test_a_yes_taken_back_can_be_given_again_while_the_application_uses_the_entry(anna):
    c, _ = anna
    bind(c)
    say(c, True)
    using(c, "person:anna")
    (doc,) = asked(c)
    c.portal.call(agreements.withdraw, c.rt, doc["id"], "anna", "anna")
    (shown,) = agreements.of(c.rt.store, "anna")
    assert shown["how"] == "withdrawn"
    with pytest.raises(KeyError):  # only a yes: a second no changes nothing
        c.portal.call(agreements.answer, c.rt, doc["id"], "anna", "anna", False)
    assert bind(c).status_code == 409  # others still wait out the seven days
    c.portal.call(agreements.answer, c.rt, doc["id"], "anna", "anna", True)
    assert agreements.allowed(c.rt.store, "media-library", media(c).adapter, "tmdb", "person:anna")


def test_a_yes_taken_back_is_no_longer_shown_once_the_entry_is_not_used(anna):
    c, _ = anna
    bind(c)
    say(c, True)
    (doc,) = asked(c)
    c.portal.call(agreements.withdraw, c.rt, doc["id"], "anna", "anna")
    assert agreements.of(c.rt.store, "anna") == []


def test_the_yes_is_gone_even_when_the_job_that_removes_the_value_is_not_made(anna, monkeypatch):
    c, _ = anna
    bind(c, "person:demo")
    using(c, "person:demo")
    (doc,) = asked(c)

    async def refused(*args, **kwargs):
        raise JobError("The application is busy.")

    monkeypatch.setattr(configure, "take_value_out", refused)
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={"remove": True})
    assert r.status_code == 200, r.text
    assert r.json()["job"] is None and r.json()["job_failed"] is True
    assert asked(c)[0]["state"] == "declined"


def test_an_unexpected_failure_of_that_job_is_not_shown_to_the_page(anna, monkeypatch):
    c, _ = anna
    bind(c, "person:demo")
    using(c, "person:demo")
    (doc,) = asked(c)

    async def broken(*args, **kwargs):
        raise ValueError("/var/lib/opstend/state.db: internal detail")

    monkeypatch.setattr(configure, "take_value_out", broken)
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={"remove": True})
    assert r.status_code == 200, r.text
    assert r.json()["job"] is None
    assert r.json()["job_failed"] is True
    assert "internal detail" not in r.text


def taken_back_in_use(c) -> str:
    bind(c, "person:demo")
    using(c, "person:demo")
    (doc,) = asked(c)
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/withdraw", json={})
    assert r.status_code == 200, r.text
    return f"/api/subscriptions/agreements/{doc['id']}/remove-value"


def test_the_value_can_still_be_removed_after_the_yes_is_taken_back(anna):
    c, _ = anna
    url = taken_back_in_use(c)
    r = c.post(url)
    assert r.status_code == 200, r.text
    assert c.rt.engine.get(r.json()["job"]).state == "awaiting_approval"
    assert c.post(url).json()["job"] == r.json()["job"], "not a second job beside a waiting one"


def test_why_the_removal_job_is_refused_is_said_on_the_second_try(anna, monkeypatch):
    c, _ = anna
    url = taken_back_in_use(c)

    async def refused(*args, **kwargs):
        raise JobError("The application is busy.")

    monkeypatch.setattr(configure, "take_value_out", refused)
    r = c.post(url)
    assert (r.status_code, r.json()["detail"]) == (409, "The application is busy.")


def test_only_a_withdrawn_yes_has_a_value_to_remove(anna):
    c, _ = anna
    bind(c, "person:demo")
    using(c, "person:demo")
    (doc,) = asked(c)
    r = c.post(f"/api/subscriptions/agreements/{doc['id']}/remove-value")
    assert r.status_code == 404, "the yes still holds"
