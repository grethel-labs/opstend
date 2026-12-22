"""The Directory group `ai`: made with OpsTend's account, once per Directory."""

import asyncio
import json

import httpx
import pytest

from opstend import directory, directory_groups
from opstend.adapters import freeipa
from opstend.config import Config
from opstend.core.jobs import Job, JobState
from opstend.runtime import Runtime
from test_freeipa import SILENT, trust  # noqa: F401 - fixture


class PeopleIPA:
    """FreeIPA's people and groups, as far as OpsTend reads and changes them."""

    def __init__(self, pem):
        self.pem = pem
        self.groups: dict[str, str] = {"admins": "", "opstend-admins": ""}
        # uid -> (direct groups, indirect groups, locked)
        self.users: dict[str, tuple[list[str], list[str], bool]] = {}
        self.calls: list[tuple[str, list]] = []
        self.down = False
        self.fail = None  # raised instead of an answer
        self.made_meanwhile = False

    def __call__(self, request):
        if self.down:
            raise httpx.ConnectError("down")
        path = request.url.path
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        if self.fail is not None:
            raise self.fail()
        data = json.loads(request.content)
        method, args, opts = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args))
        missing = {"error": {"name": "NotFound", "message": "not found"}, "result": None}
        if method == "group_show":
            if args[0] not in self.groups:
                return httpx.Response(200, json=missing)
            return httpx.Response(200, json={"result": {"result": {"cn": [args[0]]}}})
        if method == "group_add":
            if self.made_meanwhile:
                self.groups[args[0]] = "made by a person"
                there = {"name": "DuplicateEntry", "message": "group already exists"}
                return httpx.Response(200, json={"error": there, "result": None})
            self.groups[args[0]] = opts.get("description", "")
        if method == "user_show":
            if args[0] not in self.users:
                return httpx.Response(200, json=missing)
            direct, indirect, locked = self.users[args[0]]
            found = {"uid": [args[0]], "memberof_group": direct, "nsaccountlock": locked}
            if indirect:
                found["memberofindirect_group"] = indirect
            return httpx.Response(200, json={"result": {"result": found}})
        if method.endswith("_find"):
            return httpx.Response(200, json={"result": {"count": 1, "truncated": False}})
        return httpx.Response(200, json={"result": {"result": {}}})


async def connected(rt, ipa, config, pem, monkeypatch):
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


@pytest.fixture
async def fleet(trust, tmp_path, monkeypatch):  # noqa: F811
    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = PeopleIPA(pem)
    await connected(rt, ipa, config, pem, monkeypatch)
    yield rt, ipa
    await rt.stop()


async def run(rt, proposal):
    job = await rt.engine.preview(
        Job(title="t", category="system", target=proposal["target"], steps=proposal["steps"],
            requested_by="opstend")
    )  # fmt: skip
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def test_the_group_ai_is_made_once_on_an_existing_installation(fleet):
    rt, ipa = fleet
    [proposal] = directory_groups.wanted(rt)
    assert proposal["target"] == directory_groups.TARGET
    done = await run(rt, proposal)
    assert done.state == JobState.SUCCEEDED, done
    assert "ai" in ipa.groups and ("group_add", ["ai"]) in ipa.calls
    assert directory_groups.wanted(rt) == []


async def test_a_group_ai_that_is_there_is_left_alone(fleet):
    rt, ipa = fleet
    ipa.groups["ai"] = "made by a person"
    done = await run(rt, directory_groups.wanted(rt)[0])
    assert done.state == JobState.SUCCEEDED
    assert ipa.groups["ai"] == "made by a person"
    assert not [c for c in ipa.calls if c[0] == "group_add"]
    assert directory_groups.wanted(rt) == []


async def test_without_an_account_nothing_is_proposed(trust, tmp_path):  # noqa: F811
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    try:
        assert directory_groups.wanted(rt) == []
    finally:
        await rt.stop()


async def test_making_the_account_makes_the_group_too(trust):  # noqa: F811
    pem, config = trust
    ipa = PeopleIPA(pem)
    made = freeipa.FreeIPA(config, transport=httpx.MockTransport(ipa), ca_pem=pem.decode())

    async def no_change(*_a):
        return None

    made.change_password = no_change  # type: ignore[method-assign]
    await made.ensure_account("admin", "pw")
    assert "ai" in ipa.groups


async def test_a_group_that_appears_meanwhile_counts_as_done(fleet):
    rt, ipa = fleet
    ipa.made_meanwhile = True
    done = await run(rt, directory_groups.wanted(rt)[0])
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert ipa.groups["ai"] == "made by a person"
    assert directory_groups.wanted(rt) == []


@pytest.mark.parametrize("failure", SILENT)
async def test_a_failed_group_job_says_why(fleet, failure):
    rt, ipa = fleet
    ipa.fail, words = SILENT[failure]
    for proposal in (
        directory_groups.wanted(rt)[0],
        {"target": "directory/group/family",
         "steps": directory_groups.create_job(
             rt, directory_groups.GroupInput(group="family"), "admin"
         ).steps},
    ):  # fmt: skip
        done = await run(rt, proposal)
        assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
        assert words in done.steps[0].error
