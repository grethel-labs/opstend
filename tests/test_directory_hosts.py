"""Linux hosts of the fleet join the Directory's realm as jobs, and leave it with the fleet."""

import asyncio
import json

import httpx
import pytest

from opstend import directory, directory_hosts, directory_resolver
from opstend.adapters import freeipa
from opstend.adapters.runner import Result
from opstend.config import Config
from opstend.core.jobs import Job, JobState
from opstend.runtime import Runtime
from test_freeipa import SILENT, trust  # noqa: F401 - fixture

HOST = "linux:cn-0001"


class HostIPA:
    """FreeIPA's host entries."""

    def __init__(self, pem):
        self.pem = pem
        self.hosts: dict[str, dict] = {}
        self.calls: list[tuple[str, list, dict]] = []
        self.fail = None  # raised instead of an answer

    def __call__(self, request):
        path = request.url.path
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        data = json.loads(request.content)
        method, args, opts = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args, opts))
        if self.fail is not None:
            raise self.fail()
        missing = {"error": {"name": "NotFound", "message": "not found"}, "result": None}
        name = args[0] if args else None
        if method == "env":
            return httpx.Response(200, json={"result": {"result": {
                "realm": "FLEET.TEST", "domain": "fleet.test"}}})  # fmt: skip
        if (
            method in ("host_show", "host_mod", "host_disable", "host_del")
            and name not in self.hosts
        ):
            return httpx.Response(200, json=missing)
        if method == "host_show":
            return httpx.Response(200, json={"result": {"result": self.hosts[name]}})
        if method == "host_add":
            self.hosts[name] = {"has_keytab": False}
            return httpx.Response(200, json={"result": {"result": {"randompassword": "OneTime1"}}})
        if method == "host_mod":
            return httpx.Response(200, json={"result": {"result": {"randompassword": "OneTime2"}}})
        if method == "host_disable":
            self.hosts[name]["has_keytab"] = False
        if method == "host_del":
            del self.hosts[name]
        return httpx.Response(200, json={"result": {"result": {}}})


class Agent:
    """`opstend realm-apply` on the host."""

    def __init__(self, ipa, fqdn="cn-0001.home", keytab=True, refuse="", enrolled=None):
        self.ipa, self.fqdn, self.keytab, self.refuse = ipa, fqdn, keytab, refuse
        self.asked: list[dict] = []
        self.enrolled = enrolled
        self.joined = False

    async def run(self, argv, **kw):
        assert argv == [directory_hosts.OPSTEND, "realm-apply"]
        asked = json.loads(kw["input_data"])
        self.asked.append(asked)
        if asked["action"] == "status":
            out = {"fqdn": self.fqdn, "enrolled": self.enrolled, "client": True,
                   "installable": True}  # fmt: skip
        elif asked["action"] == "join" and self.enrolled:
            out = {"fqdn": self.fqdn, "joined": False, "keytab": self.keytab}
        elif asked["action"] == "join":
            if self.refuse:
                return Result(argv, 1, "", self.refuse)
            self.joined = True
            self.ipa.hosts[self.fqdn]["has_keytab"] = self.keytab
            out = {"fqdn": self.fqdn, "joined": True, "keytab": self.keytab}
        else:
            self.joined = False
            out = {"fqdn": self.fqdn, "left": True}
        return Result(argv, 0, json.dumps(out), "")


@pytest.fixture
async def fleet(trust, tmp_path, monkeypatch):  # noqa: F811
    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = HostIPA(pem)
    real = freeipa.FreeIPA.__init__
    monkeypatch.setattr(
        freeipa.FreeIPA, "__init__",
        lambda self, *a, **k: real(self, *a, **{**k, "transport": httpx.MockTransport(ipa)}),
    )  # fmt: skip
    connection = directory.ExternalConnection(
        hostname="ipa01.fleet.test", address=str(config.address), ca_pem=pem.decode(),
        ca_sha256=config.ca_sha256,
    )  # fmt: skip

    async def put(kind, id, data):
        await rt.write({"op": "put", "kind": kind, "id": id, "data": data})

    await directory.connect_external(rt, connection)
    await put("node", "node-a", {"id": "node-a", "name": "cn-0001", "address": "10.10.1.3",
                                 "state": "healthy", "host_id": HOST})  # fmt: skip
    await put("host", HOST, {"id": HOST, "name": "cn-0001", "platform": "linux",
                             "address": "10.10.1.3",
                             "os": "Debian GNU/Linux 13 (trixie) (amd64)"})  # fmt: skip
    await put(directory.KIND, directory_resolver.APPLIED,
              {"nodes": {"node-a": {"zone": "fleet.test"}}})  # fmt: skip
    yield rt, ipa, connection, put
    await rt.stop()


async def run_job(rt, steps):
    job = await rt.engine.preview(
        Job(
            title="t",
            category="system",
            target=directory_hosts.TARGET,
            steps=steps,
            requested_by="opstend",
        )
    )
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (JobState.SUCCEEDED, JobState.FAILED,
                                                   JobState.ROLLED_BACK):  # fmt: skip
            await asyncio.sleep(0.01)
    return rt.engine.get(job.id)


async def with_account(rt, connection):
    await directory._keep_password(rt, directory.ACCOUNT_SECRET, "account-password")
    await directory._save_account(rt, connection)


async def test_a_host_joins_under_its_own_name_after_a_person_agrees(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    agent = Agent(ipa)
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    assert directory_hosts.wanted(rt) == []  # no account yet
    await with_account(rt, connection)
    proposal = directory_hosts.wanted(rt)[0]
    assert proposal["ask"] is True and "cn-0001" in str(proposal["title"])
    assert "sudo rules" in str(proposal["reason"]) and "root" in str(proposal["reason"])
    done = await run_job(rt, proposal["steps"])
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert "sudo rules" in str(done.steps[0].effect) and "root" in str(done.steps[0].effect)
    join = next(a for a in agent.asked if a["action"] == "join")
    assert join == {"action": "join", "server": "ipa01.fleet.test", "domain": "fleet.test",
                    "realm": "FLEET.TEST", "ca_pem": connection.ca_pem, "otp": "OneTime1"}  # fmt: skip
    assert (
        "host_add",
        ["cn-0001.home"],
        {"force": True, "random": True, "description": "Enrolled by OpsTend"},
    ) in ipa.calls
    assert directory_hosts.enrolled(rt) == {HOST: {"fqdn": "cn-0001.home", "realm": "FLEET.TEST"}}
    assert directory_hosts.wanted(rt) == []
    # The one-time password is in no job, step or result.
    assert "OneTime1" not in done.model_dump_json()


async def test_a_host_enrolled_before_gets_a_new_key(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    ipa.hosts["cn-0001.home"] = {"has_keytab": True}
    agent = Agent(ipa)
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.SUCCEEDED
    assert [c[0] for c in ipa.calls if c[0].startswith("host_")] == [
        "host_show", "host_show", "host_disable", "host_mod"]  # fmt: skip
    assert next(a for a in agent.asked if a["action"] == "join")["otp"] == "OneTime2"


async def test_a_failed_join_leaves_nothing_behind(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    agent = Agent(ipa, keytab=False)
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.FAILED
    assert "left the realm again" in done.steps[0].error
    assert agent.asked[-1]["action"] == "leave" and not agent.joined
    assert ipa.hosts == {}  # the entry it made is gone
    assert directory_hosts.enrolled(rt) == {}


async def test_a_refusal_on_the_host_is_shown(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    monkeypatch.setattr(
        rt, "host_runner", lambda _h: Agent(ipa, refuse="the FreeIPA client is not available")
    )
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.FAILED
    assert "not available" in done.steps[0].error
    assert ipa.hosts == {}


async def test_a_host_without_a_full_name_is_refused(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    monkeypatch.setattr(rt, "host_runner", lambda _h: Agent(ipa, fqdn=""))
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.FAILED
    assert "hostname -f" in done.steps[0].error
    assert not any(c[0] == "host_add" for c in ipa.calls)


async def test_only_hosts_that_resolve_the_zone_and_have_the_client(fleet, monkeypatch):
    rt, _ipa, connection, put = fleet
    await with_account(rt, connection)
    await put(directory.KIND, directory_resolver.APPLIED, {"nodes": {}})
    assert directory_hosts.candidates(rt) == []
    await put(directory.KIND, directory_resolver.APPLIED, {"nodes": {"node-a": {}}})
    await put("host", HOST, {"id": HOST, "name": "cn-0001", "platform": "linux",
                             "os": "Alpine Linux v3.22"})  # fmt: skip
    assert directory_hosts.candidates(rt) == []


async def test_a_host_that_leaves_the_fleet_leaves_the_directory(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    monkeypatch.setattr(rt, "host_runner", lambda _h: Agent(ipa))
    await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    await rt.write({"op": "delete", "kind": "host", "id": HOST})
    removal = directory_hosts.wanted(rt)
    assert [p["steps"][0].action for p in removal] == [directory_hosts.UNENROLL]
    assert removal[0]["ask"] is False
    done = await run_job(rt, removal[0]["steps"])
    assert done.state == JobState.SUCCEEDED
    assert ipa.hosts == {} and directory_hosts.enrolled(rt) == {}


async def test_a_host_already_in_the_realm_is_only_checked(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    ipa.hosts["cn-0001.home"] = {"has_keytab": True}
    agent = Agent(ipa, enrolled={"realm": "FLEET.TEST", "server": "ipa01.fleet.test"})
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.SUCCEEDED
    assert not any(c[0] in ("host_disable", "host_mod", "host_add") for c in ipa.calls)
    assert next(a for a in agent.asked if a["action"] == "join")["otp"] == ""
    assert directory_hosts.enrolled(rt)[HOST]["realm"] == "FLEET.TEST"


async def test_a_host_enrolled_before_is_never_made_to_leave(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    ipa.hosts["cn-0001.home"] = {"has_keytab": True}
    agent = Agent(ipa, keytab=False, enrolled={"realm": "FLEET.TEST", "server": "x"})
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.FAILED
    assert "enroll it again" in done.steps[0].error
    assert not any(a["action"] == "leave" for a in agent.asked)
    assert "cn-0001.home" in ipa.hosts  # its entry stays too


async def test_a_host_in_another_realm_is_left_alone(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    agent = Agent(ipa, enrolled={"realm": "OTHER.TEST", "server": "x"})
    monkeypatch.setattr(rt, "host_runner", lambda _h: agent)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state == JobState.FAILED
    assert "OTHER.TEST" in done.steps[0].error
    assert [a["action"] for a in agent.asked] == ["status"]
    assert not any(c[0] == "host_add" for c in ipa.calls)


@pytest.mark.parametrize("failure", SILENT)
async def test_a_failed_host_job_says_why(fleet, monkeypatch, failure):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    monkeypatch.setattr(rt, "host_runner", lambda _h: Agent(ipa))
    raised, words = SILENT[failure]
    join = directory_hosts.wanted(rt)[0]["steps"]
    ipa.fail = raised
    done = await run_job(rt, join)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert words in done.steps[0].error

    ipa.fail = None
    assert (await run_job(rt, join)).state == JobState.SUCCEEDED
    await rt.write({"op": "delete", "kind": "host", "id": HOST})
    removal = directory_hosts.wanted(rt)[0]["steps"]
    ipa.fail = raised
    done = await run_job(rt, removal)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert words in done.steps[0].error


async def test_a_removal_that_cannot_be_read_back_says_why(fleet, monkeypatch):
    rt, ipa, connection, _ = fleet
    await with_account(rt, connection)
    monkeypatch.setattr(rt, "host_runner", lambda _h: Agent(ipa))
    await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    await rt.write({"op": "delete", "kind": "host", "id": HOST})
    verify = directory_hosts.Unenroll.verify
    raised, words = SILENT["no answer in time"]

    async def failing(self, *a):
        ipa.fail = raised
        return await verify(self, *a)

    monkeypatch.setattr(directory_hosts.Unenroll, "verify", failing)
    done = await run_job(rt, directory_hosts.wanted(rt)[0]["steps"])
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert words in done.steps[0].error
