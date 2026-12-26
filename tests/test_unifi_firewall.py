"""Firewall policies of a UniFi gateway as a job. The console here keeps what it is sent,
in the shapes of the UniFi Network API 10.6 documentation."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest

from opstend.core.jobs import PERSON, Context, JobError
from opstend.network import unifi_firewall as uf
from opstend.network.sources.unifi_api import UnifiApi
from opstend.network.unifi_firewall import PolicyChange, PolicyError

SITE = str(UUID(int=1))
MGMT, IOT, TRUSTED = (str(UUID(int=n)) for n in (40, 41, 42))
PREFIX = f"/proxy/network/integration/v1/sites/{SITE}"


class Console:
    def __init__(self) -> None:
        self.policies: dict[str, dict[str, Any]] = {}
        self.fail_after: int | None = None  # creates that work before one is refused
        self.lose_answer = False
        self.change: Any = None  # what the console makes of a policy it is sent
        self.nets = {
            str(UUID(int=30)): ("management", "10.10.255.254", MGMT),
            str(UUID(int=31)): ("iot", "10.60.255.254", IOT),
            str(UUID(int=32)): ("trusted", "10.80.255.254", TRUSTED),
        }
        self.add("mine", {"origin": "USER_DEFINED"}, "", MGMT, IOT)

    def add(self, name, metadata, description, a, b) -> str:
        i = str(uuid4())
        self.policies[i] = {"id": i, "index": 10000, "name": name, "enabled": True,
                            "description": description, "metadata": metadata,
                            "action": {"type": "BLOCK"}, "source": {"zoneId": a},
                            "destination": {"zoneId": b}, "loggingEnabled": False,
                            "ipProtocolScope": {"ipVersion": "IPV4"}}  # fmt: skip
        return i

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/proxy/network/integration/v1/sites":
            return self.page([{"id": SITE, "name": "default"}], request)
        path = path.removeprefix(PREFIX)
        if path == "/networks":
            return self.page([{"id": i, "name": n[0]} for i, n in self.nets.items()], request)
        if path.startswith("/networks/"):
            i = path.rpartition("/")[2]
            name, ip, zone = self.nets[i]
            return httpx.Response(200, json={
                "id": i, "name": name, "zoneId": zone,
                "ipv4Configuration": {"hostIpAddress": ip, "prefixLength": 16}})  # fmt: skip
        if path == "/firewall/zones":
            zones = {MGMT: "Management", IOT: "IoT", TRUSTED: "Trusted"}
            return self.page([{"id": i, "name": n, "networkIds": []} for i, n in zones.items()],
                             request)  # fmt: skip
        if path == "/firewall/policies" and request.method == "GET":
            return self.page(list(self.policies.values()), request)
        if path == "/firewall/policies" and request.method == "POST":
            if self.fail_after == 0:
                return httpx.Response(400, json={"message": "zone pair is not allowed"})
            if self.fail_after is not None:
                self.fail_after -= 1
            body = json.loads(request.content)
            assert not {"id", "index", "metadata"} & set(body)
            i = str(uuid4())
            made = {**body, "id": i, "index": 10001, "metadata": {"origin": "USER_DEFINED"}}
            if self.change is not None:
                self.change(made)
            self.policies[i] = made
            if self.lose_answer:
                raise httpx.ReadTimeout("no answer")
            return httpx.Response(201, json=made)
        if path.startswith("/firewall/policies/") and request.method == "DELETE":
            found = self.policies.pop(path.rpartition("/")[2], None)
            return httpx.Response(200 if found else 404)
        raise AssertionError((request.method, path))

    @staticmethod
    def page(rows: list[dict[str, Any]], request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json={"data": rows[offset : offset + 100], "offset": offset,
                                         "totalCount": len(rows)})  # fmt: skip


@pytest.fixture
def world(monkeypatch):
    console = Console()
    source = UnifiApi("unifi-home", "Home", "https://192.0.2.1", "k",
                      transport=httpx.MockTransport(console))  # fmt: skip
    monkeypatch.setattr(uf.network_modules, "sources", lambda rt: [source])
    rt = SimpleNamespace(
        store=None, fleet=lambda: SimpleNamespace(nodes=lambda: [SimpleNamespace(address=a)
                                                                for a in ("10.10.1.3", "n1")])
    )  # fmt: skip
    return console, rt, uf.UnifiFirewall(rt)


def allow(**more: Any) -> PolicyChange:
    return PolicyChange(**{"name": "ws to home", "source_addresses": ["10.10.111.78"],
                           "destination": ["10.60.0.0/16"], **more})  # fmt: skip


async def propose(rt, change: PolicyChange):
    job = await uf.build(rt, "home", change, "alice")
    ctx = Context(job=job, store=None, log=lambda m: None)
    return job, job.steps[0].params, ctx


async def test_a_policy_is_added_as_shown_read_back_and_taken_back(world):
    console, rt, action = world
    before = dict(console.policies)
    job, params, ctx = await propose(rt, allow(protocol="tcp", ports=["443", "8000-8010"]))
    assert params[PERSON] is True and job.category == "network"
    effect = await action.preview(params, ctx)
    assert "+ ws to home: ALLOW 10.10.111.78 (Management) → 10.60.0.0/16 (IoT) tcp" in effect
    assert "port 443, 8000-8010" in effect
    assert "mine" in effect  # the person's own policy between the same zones
    assert "no timer" in effect
    assert console.policies == before  # a preview changes nothing

    result = await action.run(params, ctx)
    made = console.policies[result["made"][0]]
    assert made["action"] == {"type": "ALLOW", "allowReturnTraffic": True}
    assert made["source"] == {
        "zoneId": MGMT,
        "trafficFilter": {
            "type": "IP_ADDRESS",
            "ipAddressFilter": {"type": "IP_ADDRESSES", "matchOpposite": False,
                                "items": [{"type": "IP_ADDRESS", "value": "10.10.111.78"}]},
        },
    }  # fmt: skip
    assert made["destination"]["trafficFilter"]["portFilter"]["items"] == [
        {"type": "PORT_NUMBER", "value": 443},
        {"type": "PORT_NUMBER_RANGE", "start": 8000, "stop": 8010},
    ]
    assert made["ipProtocolScope"]["protocolFilter"]["protocolNumber"] == 6
    assert await action.verify(params, ctx, result)
    await action.rollback(params, ctx, result)
    assert console.policies == before


async def test_addresses_in_several_zones_become_a_policy_each(world):
    _console, rt, _action = world
    _job, params, _ = await propose(rt, allow(destination=["10.60.0.10", "10.80.0.0/16"]))
    assert [p["name"] for p in params["add"]] == ["ws to home 1/2", "ws to home 2/2"]
    assert [p["destination"]["zoneId"] for p in params["add"]] == [IOT, TRUSTED]


async def test_a_refused_policy_leaves_nothing_of_the_job(world):
    console, rt, action = world
    before = dict(console.policies)
    _job, params, ctx = await propose(rt, allow(destination=["10.60.0.10", "10.80.0.0/16"]))
    console.fail_after = 1
    with pytest.raises(JobError, match=r"zone pair is not allowed.*Nothing of it was kept"):
        await action.run(params, ctx)
    assert console.policies == before


async def test_a_policy_whose_answer_was_lost_is_found_and_removed(world):
    console, rt, action = world
    before = dict(console.policies)
    _job, params, ctx = await propose(rt, allow())
    console.lose_answer = True
    with pytest.raises(JobError, match="Nothing of it was kept"):
        await action.run(params, ctx)
    assert console.policies == before


async def test_a_policy_the_console_made_differently_does_not_pass(world):
    console, rt, action = world
    _job, params, ctx = await propose(rt, allow())
    console.change = lambda made: made["source"].pop("trafficFilter")  # open to the whole zone
    result = await action.run(params, ctx)
    assert not await action.verify(params, ctx, result)
    assert action.take_back_unconfirmed


async def test_only_policies_opstend_made_are_removed_and_they_come_back(world):
    console, rt, action = world
    mine = next(iter(console.policies))
    with pytest.raises(PolicyError, match="only UniFi policies it made"):
        await uf.build(rt, "home", PolicyChange(remove=[mine]), "alice")
    _job, params, ctx = await propose(rt, allow())
    made = (await action.run(params, ctx))["made"][0]

    _job, params, ctx = await propose(rt, PolicyChange(remove=[made]))
    assert "- ws to home" in await action.preview(params, ctx)
    result = await action.run(params, ctx)
    assert made not in console.policies and await action.verify(params, ctx, result)
    await action.rollback(params, ctx, result)
    assert sorted(p["name"] for p in console.policies.values()) == ["mine", "ws to home"]


async def test_a_policy_changed_since_the_preview_is_not_removed(world):
    console, rt, action = world
    _job, params, ctx = await propose(rt, allow())
    made = (await action.run(params, ctx))["made"][0]
    _job, params, ctx = await propose(rt, PolicyChange(remove=[made]))
    console.policies[made]["enabled"] = False
    with pytest.raises(JobError, match="changed since the preview"):
        await action.run(params, ctx)
    assert made in console.policies


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"destination": ["192.168.77.1"]}, "in no network"),
        ({"destination": ["printer"]}, "not an IPv4 address"),
        ({"ports": ["443"]}, "need a protocol"),
        ({"ports": ["0"], "protocol": "tcp"}, "not a port"),
        ({"ports": ["90-80"], "protocol": "tcp"}, "not a port"),
        ({"name": " "}, "needs a name"),
        ({"source_addresses": []}, "from which addresses"),
        ({"action": "block", "source_addresses": ["10.10.0.0/16"]}, "a node of OpsTend"),
    ],
)
async def test_what_cannot_be_right_is_refused_before_a_job(world, change, said):
    _console, rt, _action = world
    with pytest.raises(PolicyError, match=said):
        await uf.build(rt, "home", allow(**change), "alice")


async def test_a_policy_can_be_added_switched_off(world):
    _console, rt, action = world
    _job, params, ctx = await propose(rt, allow(enabled=False))
    assert "switched off" in await action.preview(params, ctx)
    assert params["add"][0]["enabled"] is False


def test_only_a_person_who_administers_approves_it():
    from opstend.actions import ADMIN_ONLY, OWN_ENDPOINT

    assert uf.ACTION in ADMIN_ONLY and uf.ACTION in OWN_ENDPOINT
