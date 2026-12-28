"""A person's entries stay with the sign-in they were made with
(docs/design-subscriptions.md)."""

from datetime import UTC, datetime, timedelta

import pytest

from appbao import in_use, install, real_runtime
from opstend import ai_keys, person_binding
from opstend.disaster import archive, copies
from opstend.subscriptions import store
from opstend.workloads import agreements

ANNA, SECOND = "oidc-aaaa", "oidc-bbbb"


@pytest.fixture
def rt(tmp_path, monkeypatch):
    runtime = real_runtime(tmp_path)
    monkeypatch.setattr(runtime, "fresh", lambda: False)
    for kind in (store.ENTRY, ai_keys.KIND):  # the demo's, which this is not
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    return runtime


def account(rt, uid, name="anna"):
    doc = {"id": uid, "name": name, "role": "viewer", "source": "oidc", "directory_name": name}
    rt.store.put("user", uid, doc)
    return doc


def entry(rt, by, name="anna", service="spotify"):
    ident = f"person:{name}:{service}"
    doc = {"id": ident, "holder": f"person:{name}", "service": service, "by": by, "fields": []}
    rt.store.put(store.ENTRY, ident, doc)


def key(rt, by, name="anna"):
    rt.store.put(ai_keys.KIND, "k1", {"id": "k1", "person": name, "created_by": by})


def bound_to(rt, app_holder="person:anna"):
    rt.store.put(
        "workload",
        "tunes",
        {"id": "tunes", "state": "running", "subscriptions": {"spotify": app_holder}},
    )


def test_one_provider_nobody_notices(rt):
    anna = account(rt, ANNA)
    assert person_binding.person_of(rt, anna) == "anna"
    entry(rt, ANNA)
    assert person_binding.person_of(rt, anna) == "anna"


@pytest.mark.parametrize("data", [entry, key])
def test_what_an_account_made_stays_with_that_account(rt, data):
    anna = account(rt, ANNA)
    data(rt, ANNA)
    other = account(rt, SECOND)
    assert person_binding.person_of(rt, anna) == "anna"
    assert person_binding.person_of(rt, other) is None
    assert person_binding.blocked(rt, other)


def test_an_application_s_binding_keeps_the_name_without_any_maker(rt):
    account(rt, ANNA)
    bound_to(rt)  # an entry in the password manager, say: nobody's account made it
    other = account(rt, SECOND)
    assert person_binding.person_of(rt, other) is None


def test_data_of_two_accounts_is_not_guessed(rt):
    anna, other = account(rt, ANNA), account(rt, SECOND)
    entry(rt, ANNA)
    entry(rt, SECOND, service="github")
    assert person_binding.person_of(rt, anna) is None
    assert person_binding.person_of(rt, other) is None
    assert person_binding.why(rt, anna) == person_binding.SEVERAL


def test_a_name_with_nothing_locks_nobody_out(rt):
    account(rt, SECOND)  # signed in earlier, made nothing
    anna = account(rt, ANNA)
    assert person_binding.person_of(rt, anna) == "anna"


async def test_the_binding_outlives_the_record_it_was_read_from(rt):
    anna = account(rt, ANNA)
    bound_to(rt)
    entry(rt, ANNA)
    await person_binding.keep(rt)
    rt.store.delete(store.ENTRY, "person:anna:spotify")
    other = account(rt, SECOND)
    assert person_binding.person_of(rt, anna) == "anna"
    assert person_binding.person_of(rt, other) is None


async def test_first_maker_of_a_name_gets_a_way_out_and_sees_nothing_after(rt, monkeypatch):
    await in_use(rt, install(monkeypatch))
    other = account(rt, SECOND)
    entry(rt, SECOND)
    anna = account(rt, ANNA)
    assert person_binding.person_of(rt, anna) is None
    await person_binding.release(rt, ["anna"], {"anna": ANNA}, by="oidc-admin", fresh=True)
    assert person_binding.person_of(rt, anna) == "anna"
    assert person_binding.person_of(rt, other) is None
    # "made by someone else": nothing of theirs is hers now
    assert rt.store.list(store.ENTRY) == []


async def test_the_same_person_keeps_what_she_had(rt):
    account(rt, ANNA)
    entry(rt, ANNA)
    new = account(rt, SECOND)
    await person_binding.release(rt, ["anna"], {"anna": SECOND}, by="oidc-admin", fresh=False)
    assert person_binding.person_of(rt, new) == "anna"
    assert len(rt.store.list(store.ENTRY)) == 1


async def test_without_the_code_it_takes_72_hours_and_the_old_account_can_say_no(rt):
    anna = account(rt, ANNA)
    entry(rt, ANNA)
    new = account(rt, SECOND)
    now = datetime.now(UTC)
    await person_binding.ask(rt, "anna", SECOND, by="oidc-admin", fresh=False, now=now)
    await person_binding.keep(rt, now + timedelta(hours=71))
    assert person_binding.person_of(rt, new) is None
    with pytest.raises(PermissionError):
        await person_binding.decline(rt, "anna", new)
    await person_binding.decline(rt, "anna", anna)
    await person_binding.keep(rt, now + timedelta(hours=73))
    assert person_binding.person_of(rt, new) is None
    with pytest.raises(person_binding.Declined):  # not worn down by asking again
        await person_binding.ask(rt, "anna", SECOND, by="oidc-admin", fresh=False, now=now)
    account(rt, "oidc-cccc")  # the pause is for the name, whichever account
    with pytest.raises(person_binding.Declined):
        await person_binding.ask(rt, "anna", "oidc-cccc", by="oidc-admin", fresh=True, now=now)
    later = now + timedelta(days=8)
    await person_binding.ask(rt, "anna", SECOND, by="oidc-admin", fresh=False, now=later)
    await person_binding.keep(rt, later + timedelta(hours=73))
    assert person_binding.person_of(rt, new) == "anna"
    assert person_binding.person_of(rt, anna) is None


def test_the_recovery_code_is_checked_and_not_kept(rt):
    code, public = archive.new_kit()
    rt.store.set_meta(copies.KIT, f'{{"public": "{public}"}}')
    assert person_binding.code_fits(rt, code)
    assert not person_binding.code_fits(rt, archive.new_kit()[0])
    assert not person_binding.code_fits(rt, "nonsense")


def test_not_enforced_until_every_controller_knows(rt):
    anna = account(rt, ANNA)
    entry(rt, ANNA)
    other = account(rt, SECOND)
    voter = rt.raft.voters[0]
    node = rt.store.get("node", voter)
    rt.store.put("node", voter, {**(node or {"id": voter}), "features": []})
    assert person_binding.person_of(rt, other) == "anna"
    assert person_binding.blocked(rt, other)  # seen already, and recorded
    rt.store.put("node", voter, {"id": voter, "features": [person_binding.FEATURE]})
    assert person_binding.person_of(rt, other) is None
    assert person_binding.person_of(rt, anna) == "anna"


async def test_once_it_counts_an_earlier_controller_opens_nothing(rt):
    anna = account(rt, ANNA)
    entry(rt, ANNA)
    other = account(rt, SECOND)
    voter = rt.raft.voters[0]
    rt.store.put("node", voter, {"id": voter, "features": [person_binding.FEATURE]})
    await person_binding.keep(rt)
    rt.store.put("node", voter, {"id": voter, "features": []})
    assert person_binding.person_of(rt, other) is None
    assert person_binding.person_of(rt, anna) == "anna"


@pytest.mark.parametrize("change", ["gone", "renamed"])
async def test_a_release_to_an_account_that_no_longer_carries_the_name_is_dropped(rt, change):
    anna = account(rt, ANNA)
    entry(rt, ANNA)
    account(rt, SECOND)
    now = datetime.now(UTC)
    await person_binding.ask(rt, "anna", SECOND, by="oidc-admin", fresh=True, now=now)
    if change == "gone":
        rt.store.delete("user", SECOND)
    else:
        account(rt, SECOND, name="bob")
    await person_binding.keep(rt, now + timedelta(hours=73))
    assert rt.store.get(person_binding.RELEASE, "anna") is None
    assert person_binding.person_of(rt, anna) == "anna"
    assert len(rt.store.list(store.ENTRY)) == 1


def approval(rt, state="agreed", by=ANNA, how="asked"):
    ident = "anna:tunes:spotify"
    doc = agreements._record("anna", "tunes", "m", "spotify", state, how, answered_by=by)
    rt.store.put(agreements.KIND, ident, doc)


@pytest.mark.parametrize("state", ["agreed", "declined"])
def test_an_answer_is_the_answering_account_s(rt, state):
    anna = account(rt, ANNA)
    approval(rt, state)
    other = account(rt, SECOND)
    assert person_binding.person_of(rt, anna) == "anna"
    assert person_binding.person_of(rt, other) is None


def test_a_question_alone_holds_nothing(rt):
    approval(rt, "asked", by="")  # an administrator asked: nothing of the person's
    account(rt, SECOND)
    anna = account(rt, ANNA)
    assert person_binding.person_of(rt, anna) == "anna"


@pytest.mark.parametrize("fresh", [True, False])
async def test_approvals_go_with_somebody_else_and_stay_with_the_same_person(rt, fresh):
    account(rt, SECOND)
    approval(rt, by=SECOND)
    account(rt, ANNA)
    await person_binding.release(rt, ["anna"], {"anna": ANNA}, by="oidc-admin", fresh=fresh)
    assert len(rt.store.list(agreements.KIND)) == (0 if fresh else 1)


async def test_the_answer_records_the_account(rt):
    approval(rt, "asked", by="")
    doc = await agreements.answer(rt, "anna:tunes:spotify", "anna", ANNA, True)
    assert doc["answered_by"] == ANNA
