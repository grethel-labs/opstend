"""People and groups of the Directory: listed live, changed as jobs, first password once."""

import asyncio
import json

import httpx
import pytest

from opstend import directory, directory_people
from opstend.adapters import freeipa
from opstend.config import Config
from opstend.core.jobs import JobState
from opstend.runtime import Runtime
from test_freeipa import trust  # noqa: F401 - fixture

FIELDS = {"op": "add", "user": "ada", "first": "Ada", "last": "Lovelace", "group": ""}


class PeopleIPA:
    """FreeIPA's users and groups, answering like FreeIPA 4.13."""

    def __init__(self, pem):
        self.pem = pem
        self.users = {"admin": {"givenname": "Administrator", "sn": "Admin", "locked": False},
                      "opstend": {"givenname": "OpsTend", "sn": "Service", "locked": False}}  # fmt: skip
        self.groups = {"admins": {"admin"}, "ipausers": {"opstend"}, "staff": set()}
        self.calls: list[tuple[str, list, dict]] = []
        self.refuse_join = False
        self.ignore = ""  # a method FreeIPA answers but does not carry out

    def _entry(self, uid):
        u = self.users[uid]
        return {"uid": [uid], "givenname": [u["givenname"]], "sn": [u["sn"]],
                "nsaccountlock": u["locked"]}  # fmt: skip

    def __call__(self, request):
        path = request.url.path
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        data = json.loads(request.content)
        method, args, opts = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args, opts))
        ok = {"result": {"result": {}}}
        missing = {"error": {"name": "NotFound", "message": "not found"}, "result": None}
        if method == self.ignore:
            return httpx.Response(200, json=ok)
        if method == "user_find":
            return httpx.Response(200, json={"result": {
                "result": [self._entry(u) for u in self.users], "truncated": False}})  # fmt: skip
        if method == "group_find":
            return httpx.Response(200, json={"result": {"truncated": False, "result": [
                {"cn": [g], "member_user": sorted(m)} for g, m in self.groups.items()]}})  # fmt: skip
        uid = args[0] if args else None
        if method == "user_show":
            if uid not in self.users:
                return httpx.Response(200, json=missing)
            return httpx.Response(200, json={"result": {"result": self._entry(uid)}})
        if method == "user_add":
            if uid in self.users:
                return httpx.Response(
                    200, json={"error": {"name": "DuplicateEntry", "message": "exists"}}
                )
            self.users[uid] = {"givenname": opts["givenname"], "sn": opts["sn"], "locked": False}
        if method == "user_del":
            self.users.pop(uid)
        if method in ("user_disable", "user_enable"):
            lock = method == "user_disable"
            if self.users[uid]["locked"] == lock:
                name = "AlreadyInactive" if lock else "AlreadyActive"
                return httpx.Response(200, json={"error": {"name": name, "message": "already"}})
            self.users[uid]["locked"] = lock
        if method == "user_mod" and opts.get("random"):
            return httpx.Response(200, json={"result": {"result": {"randompassword": "First1Pw"}}})
        if method == "group_show":
            return httpx.Response(200, json={"result": {"result": {
                "member_user": sorted(self.groups[uid])}}})  # fmt: skip
        if method in ("group_add_member", "group_remove_member"):
            who = opts["user"][0]
            if self.refuse_join:
                return httpx.Response(200, json={"result": {"completed": 0, "failed": {
                    "member": {"user": [[who, "Insufficient access"]], "group": []}}}})  # fmt: skip
            if method == "group_add_member":
                self.groups[uid].add(who)
            else:
                self.groups[uid].discard(who)
            return httpx.Response(200, json={"result": {"completed": 1, "failed": {
                "member": {"user": [], "group": []}}}})  # fmt: skip
        return httpx.Response(200, json=ok)


@pytest.fixture
async def fleet(trust, tmp_path, monkeypatch):  # noqa: F811
    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = PeopleIPA(pem)
    real = freeipa.FreeIPA.__init__
    monkeypatch.setattr(
        freeipa.FreeIPA, "__init__",
        lambda self, *a, **k: real(self, *a, **{**k, "transport": httpx.MockTransport(ipa)}),
    )  # fmt: skip
    connection = directory.ExternalConnection(
        hostname="ipa01.fleet.test", address=str(config.address), ca_pem=pem.decode(),
        ca_sha256=config.ca_sha256,
    )  # fmt: skip
    await directory.connect_external(rt, connection)
    await directory._keep_password(rt, directory.ACCOUNT_SECRET, "account-password")
    await directory._save_account(rt, connection)
    yield rt, ipa
    await rt.stop()


async def run(rt, change):
    job = await rt.engine.preview(directory_people.job(directory_people.Change(**change), "admin"))
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_people_and_groups_are_listed(fleet):
    rt, _ipa = fleet
    found = await directory_people.listing(rt)
    assert [p["user"] for p in found["people"]] == ["admin", "opstend"]
    admin = found["people"][0]
    assert admin == {"user": "admin", "name": "Administrator Admin", "locked": False,
                     "groups": ["admins"], "protected": True}  # fmt: skip
    assert [g["name"] for g in found["groups"]] == ["admins", "ipausers", "staff"]


async def test_a_person_is_added_locked_unlocked_and_put_in_a_group(fleet):
    rt, ipa = fleet
    done = await run(rt, FIELDS)
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert "Ada Lovelace" in done.steps[0].effect and "without a password" in done.steps[0].effect
    assert ipa.users["ada"]["givenname"] == "Ada"
    assert not any(c[0] == "user_add" and "userpassword" in c[2] for c in ipa.calls)
    assert (await run(rt, {**FIELDS, "op": "lock"})).state == JobState.SUCCEEDED
    assert ipa.users["ada"]["locked"] is True
    assert (await run(rt, {**FIELDS, "op": "lock"})).state == JobState.SUCCEEDED  # already
    assert (await run(rt, {**FIELDS, "op": "unlock"})).state == JobState.SUCCEEDED
    assert ipa.users["ada"]["locked"] is False
    assert (await run(rt, {**FIELDS, "op": "join", "group": "staff"})).state == JobState.SUCCEEDED
    assert "ada" in ipa.groups["staff"]
    assert (await run(rt, {**FIELDS, "op": "leave", "group": "staff"})).state == JobState.SUCCEEDED
    assert "ada" not in ipa.groups["staff"]


async def test_adding_someone_who_exists_is_refused(fleet):
    rt, _ipa = fleet
    await run(rt, FIELDS)
    done = await run(rt, FIELDS)
    assert done.state == JobState.FAILED and "already exists" in done.steps[0].error


async def test_a_group_refusal_reported_inside_the_answer_fails_the_job(fleet):
    rt, ipa = fleet
    await run(rt, FIELDS)
    ipa.refuse_join = True
    done = await run(rt, {**FIELDS, "op": "join", "group": "staff"})
    assert done.state == JobState.FAILED and "Insufficient access" in done.steps[0].error
    assert "ada" not in ipa.groups["staff"]


async def test_a_change_the_directory_does_not_carry_out_fails_and_is_put_back(fleet):
    rt, ipa = fleet
    await run(rt, FIELDS)
    ipa.ignore = "user_disable"
    done = await run(rt, {**FIELDS, "op": "lock"})
    assert done.state == JobState.FAILED and "did not confirm" in done.steps[0].error
    assert ipa.users["ada"]["locked"] is False


@pytest.mark.parametrize("user", ["admin", "opstend"])
async def test_the_administrator_and_opstend_itself_are_not_changed(fleet, user):
    rt, _ipa = fleet
    with pytest.raises(ValueError, match="does not change"):
        directory_people.job(directory_people.Change(**{**FIELDS, "op": "lock", "user": user}), "a")
    with pytest.raises(ValueError, match="does not change"):
        await directory_people.first_password(rt, user)


async def test_a_first_password_is_returned_once_and_kept_nowhere(fleet):
    rt, _ipa = fleet
    await run(rt, FIELDS)
    assert await directory_people.first_password(rt, "ada") == "First1Pw"
    assert "First1Pw" not in json.dumps([j.model_dump(mode="json") for j in rt.engine.list()])
    assert "First1Pw" not in json.dumps(rt.store.list(directory.KIND))
    with pytest.raises(ValueError, match="not in the Directory"):
        await directory_people.first_password(rt, "nobody")


@pytest.mark.parametrize(
    "bad",
    [
        {**FIELDS, "user": "Ada Lovelace"},
        {**FIELDS, "user": "ada;rm"},
        {**FIELDS, "first": "Ada\nroot"},
        {**FIELDS, "op": "delete"},
        {**FIELDS, "op": "join", "group": "staff\nadmins"},
        {**FIELDS, "op": "join", "group": "staff "},
        {**FIELDS, "extra": 1},
    ],
)
def test_changes_that_could_mean_something_else_are_refused(bad):
    with pytest.raises(ValueError):
        directory_people.Change(**bad).checked()


def test_the_directorys_own_groups_with_a_space_can_be_chosen():
    assert directory_people.Change(**{**FIELDS, "op": "join", "group": "trust admins"}).group


def test_a_new_person_needs_a_name_and_a_group_change_a_group():
    with pytest.raises(ValueError, match="first and a last name"):
        directory_people.Change(**{**FIELDS, "last": ""}).checked()
    with pytest.raises(ValueError, match="Choose a group"):
        directory_people.Change(**{**FIELDS, "op": "join"}).checked()
