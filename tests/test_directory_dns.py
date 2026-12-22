"""Names of the fleet in the Directory's DNS: only records OpsTend made are touched."""

import asyncio
import json

import httpx
import pytest

from opstend import directory, directory_dns
from opstend.adapters import freeipa
from opstend.config import Config
from opstend.core.jobs import Job, JobState
from opstend.runtime import Runtime
from test_freeipa import SILENT, trust  # noqa: F401 - fixture

ZONE = "fleet.test"


class DnsIPA:
    """FreeIPA's DNS: zone fleet.test with the Directory's own name and one of a person."""

    def __init__(self, pem):
        self.pem = pem
        self.records = {"ipa01": ["10.20.30.10"], "printer": ["10.0.0.99"]}
        self.calls: list[tuple[str, list]] = []
        self.refuse: str | None = None
        self.fail = None  # raised instead of an answer to `fail_on` (None: to every call)
        self.fail_on: str | None = None

    def __call__(self, request):
        path = request.url.path
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            return httpx.Response(200, headers={"set-cookie": "ipa_session=x"})
        data = json.loads(request.content)
        method, args, opts = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args))
        if self.fail is not None and self.fail_on in (None, method):
            raise self.fail()
        missing = {"error": {"name": "NotFound", "message": "not found"}, "result": None}
        if method == self.refuse:
            return httpx.Response(200, json={"error": {"name": "ACIError", "message": "no"}})
        if method == "dnszone_show":
            return httpx.Response(
                200, json={"result": {"result": {}}} if args[0] == ZONE else missing
            )
        name = args[1] if len(args) > 1 else None
        if method == "dnsrecord_show":
            if name not in self.records:
                return httpx.Response(200, json=missing)
            return httpx.Response(200, json={"result": {"result": {"arecord": self.records[name]}}})
        if method == "dnsrecord_add":
            self.records.setdefault(name, []).extend(opts["arecord"])
        if method == "dnsrecord_del":
            self.records[name] = [a for a in self.records.get(name, []) if a not in opts["arecord"]]
            if not self.records[name]:
                del self.records[name]
        if method.endswith("_find"):
            return httpx.Response(200, json={"result": {"count": 1, "truncated": False}})
        return httpx.Response(200, json={"result": {"result": {}}})


@pytest.fixture
async def fleet(trust, tmp_path, monkeypatch):  # noqa: F811
    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = DnsIPA(pem)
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

    async def put(kind, id, data):
        await rt.write({"op": "put", "kind": kind, "id": id, "data": data})

    await put("node", "node-a", {"id": "node-a", "name": "cn-0001", "address": "10.10.1.3",
                                 "state": "healthy"})  # fmt: skip
    await put("node", "node-v", {"id": "node-v", "name": "grethel-org", "address": "10.213.0.2",
                                 "state": "healthy"})  # fmt: skip
    await put("host", "linux:cn-0001", {"id": "linux:cn-0001", "name": "cn-0001",
                                        "platform": "linux", "address": "10.10.1.3"})  # fmt: skip
    await put("host", "linux:nas", {"id": "linux:nas", "name": "NAS Keller",
                                    "platform": "linux", "address": "203.0.113.5"})  # fmt: skip
    yield rt, ipa
    await rt.stop()


def workload(id, name, ports, state="running", address=None):
    return {
        "id": id, "name": name, "host_id": "linux:cn-0001", "state": state, "address": address,
        "services": [{"name": "web", "image": "x", "ports": ports}],
    }  # fmt: skip


async def run_job(rt, steps):
    job = await rt.engine.preview(
        Job(
            title="t",
            category="system",
            target=directory_dns.TARGET,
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
    return rt.engine.get(job.id), job


def test_labels():
    assert directory_dns.label("NAS Keller") == "nas-keller"
    assert directory_dns.label("Jellyfin_2") == "jellyfin-2"
    assert directory_dns.label("---") is None
    assert directory_dns.label("x" * 80) == "x" * 63


def test_labels_keep_the_letters_of_other_languages():
    # Written as escapes: code stays ASCII (test_languages).
    assert directory_dns.label("\u00d6ffentlicher Eingang") == "oeffentlicher-eingang"
    assert directory_dns.label("Gr\u00fc\u00dfe aus K\u00f6ln") == "gruesse-aus-koeln"
    assert directory_dns.label("Caf\u00e9 Soci\u00e9t\u00e9") == "cafe-societe"
    assert directory_dns.label("\u00c6r\u00f8 \u00c5l") == "aeroe-al"
    assert directory_dns.label("\u65e5\u672c") is None


async def test_the_fleet_gets_names_and_keeps_the_names_of_others(fleet):
    rt, ipa = fleet
    await rt.write(
        {
            "op": "put",
            "kind": "workload",
            "id": "jf",
            "data": workload(
                "jf", "Jellyfin", [{"container": 8096, "exposure": "lan"}], address="10.10.1.60/24"
            ),
        }
    )
    await rt.write(
        {
            "op": "put",
            "kind": "workload",
            "id": "db",
            "data": workload("db", "Postgres", [{"container": 5432, "exposure": "internal"}]),
        }
    )
    await rt.write(
        {
            "op": "put",
            "kind": "workload",
            "id": "pr",
            "data": workload("pr", "Printer", [{"container": 631, "exposure": "lan"}]),
        }
    )
    proposal = directory_dns.wanted(rt)[0]
    params = proposal["steps"][0].params
    assert params["zone"] == ZONE
    # A public address gets no name, an internal port none, the Directory keeps its own.
    assert params["records"] == {
        "cn-0001": "10.10.1.3", "grethel-org": "10.213.0.2", "jellyfin": "10.10.1.60",
        "printer": "10.10.1.3",
    }  # fmt: skip
    done, previewed = await run_job(rt, proposal["steps"])
    assert "jellyfin → 10.10.1.60" in previewed.steps[0].effect
    assert done.state == JobState.SUCCEEDED, done.steps[0].error
    assert ipa.records["jellyfin"] == ["10.10.1.60"]
    assert ipa.records["printer"] == ["10.0.0.99"]  # a person's record stays
    assert directory_dns.made(rt)["taken"] == ["printer"]
    assert directory_dns.wanted(rt) == []
    # The application moves to its host's address; then it is removed.
    doc = rt.store.get("workload", "jf")
    doc["address"] = None
    await rt.write({"op": "put", "kind": "workload", "id": "jf", "data": doc})
    done, _ = await run_job(rt, directory_dns.wanted(rt)[0]["steps"])
    assert ipa.records["jellyfin"] == ["10.10.1.3"]
    doc["state"] = "removed"
    await rt.write({"op": "put", "kind": "workload", "id": "jf", "data": doc})
    done, previewed = await run_job(rt, directory_dns.wanted(rt)[0]["steps"])
    assert done.state == JobState.SUCCEEDED
    assert "jellyfin" not in ipa.records and "Remove 1 name" in previewed.steps[0].effect


async def test_two_things_with_one_name_get_none(fleet):
    rt, _ = fleet
    await rt.write(
        {
            "op": "put",
            "kind": "workload",
            "id": "c",
            "data": workload(
                "c", "cn-0001", [{"container": 80, "exposure": "lan"}], address="10.10.1.61/24"
            ),
        }
    )
    want, clashes = directory_dns.wanted_names(rt)
    assert clashes == ["cn-0001"] and "cn-0001" not in want


async def test_a_refused_change_is_put_back(fleet):
    rt, ipa = fleet
    ipa.records["grethel-org"] = []
    del ipa.records["grethel-org"]
    ipa.refuse = None
    steps = directory_dns.wanted(rt)[0]["steps"]
    first, _ = await run_job(rt, steps)
    assert first.state == JobState.SUCCEEDED
    await rt.write(
        {
            "op": "put",
            "kind": "node",
            "id": "node-v",
            "data": {
                "id": "node-v",
                "name": "grethel-org",
                "address": "10.213.0.9",
                "state": "healthy",
            },
        }
    )
    ipa.refuse = "dnsrecord_add"
    done, _ = await run_job(rt, directory_dns.wanted(rt)[0]["steps"])
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    ipa.refuse = None
    assert directory_dns.wanted(rt)[0]["ask"] is True  # a person looks first


async def test_nothing_without_an_account(fleet):
    rt, _ = fleet
    settings = rt.store.get(directory.KIND, directory.SETTINGS)
    settings.pop("account")
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS, "data": settings}
    )
    assert directory_dns.wanted(rt) == []


@pytest.mark.parametrize("failure", SILENT)
# While the job changes names, and while it reads them back.
@pytest.mark.parametrize("on", ["dnszone_show", "readback"])
async def test_a_failed_names_job_says_why(fleet, failure, on, monkeypatch):
    rt, ipa = fleet
    raised, words = SILENT[failure]
    steps = directory_dns.wanted(rt)[0]["steps"]
    if on == "readback":
        verify = directory_dns.Names.verify

        async def failing(self, *a):
            ipa.fail = raised
            return await verify(self, *a)

        monkeypatch.setattr(directory_dns.Names, "verify", failing)
    else:
        ipa.fail, ipa.fail_on = raised, on
    done, _ = await run_job(rt, steps)
    assert done.state in (JobState.FAILED, JobState.ROLLED_BACK)
    assert words in done.steps[0].error
