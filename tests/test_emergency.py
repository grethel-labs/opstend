"""The emergency path as far as OpsTend decides it (docs/design-requirements.md, 5).

The gateway enforces what may leave; its own checks are in its repository. Here: who
may be allowed what, that the gateway really holds it, what is said about it, and that
it ends. A stand-in answers as the gateway's management API does.
"""

import json
from functools import partial
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import actions, i18n
from opstend.ai_tools.bridge import _As
from opstend.api.app import build_app
from opstend.api.auth import Role, Session
from opstend.workloads import emergency, uses
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Egress, NetworkPolicy, Workload
from test_service_uses import AI, World, world  # noqa: F401 - the fixture

PASSWORD = "admin-" + "p" * 40
CANARY = "zebra-crossing-7041"
ENGLISH = "en"


class Fake:
    """The management API of a gateway, as far as OpsTend uses it."""

    def __init__(self) -> None:
        self.old = False  # a version without the path
        self.deaf = False  # takes a grant and does not keep it
        self.down = False
        self.enabled = True
        self.providers: list[str] = []
        self.grants: dict[tuple[str, str], dict[str, Any]] = {}
        self.engine_down = False
        self.count = 0
        self.to: list[str] = []
        self.approved: list[tuple[str, str]] = []
        self.last: dict[str, Any] | None = None
        self.asked: list[tuple[str, str]] = []
        self.available = [
            {"name": "codex", "class": "subscription", "ready": True, "host": None,
             "models": ["codex:default"]},
            {"name": "anthropic", "class": "cloud", "ready": True, "host": "api.anthropic.com",
             "models": ["anthropic:m"]},
            {"name": "own", "class": "cloud", "ready": True, "host": "llm.example.org",
             "models": ["own:m"]},
            {"name": "gemini", "class": "subscription", "ready": False, "host": None, "models": []},
        ]  # fmt: skip

    def state(self) -> dict[str, Any]:
        grants = [{"client": c, "alias": a, **g} for (c, a), g in self.grants.items()]
        active = bool(self.engine_down and self.enabled and grants)
        return {
            "enabled": self.enabled, "providers": list(self.providers), "grants": grants,
            "engine_down": self.engine_down, "active": active,
            "since": "2026-11-30T12:00:00Z" if self.engine_down else None, "count": self.count,
            "to": self.to, "last": self.last, "note": CANARY,
            "waiting": [{"client": g["client"], "alias": g["alias"]} for g in grants
                        if active and g["ask_first"] and (g["client"], g["alias"]) not in self.approved],
            "available": self.available,
        }  # fmt: skip

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/admin/v1/emergency")
        self.asked.append((request.method, path))
        if self.down:
            raise httpx.ConnectError("no route")
        if request.headers.get("authorization") != f"Bearer {PASSWORD}":
            return httpx.Response(401, json={"error": {"code": "invalid_admin_password"}})
        if self.old:
            return httpx.Response(404, json={"error": {"code": "not_found", "message": "no"}})
        body = json.loads(request.content or b"{}")
        if request.method == "DELETE":
            _, _, client, alias = path.split("/")
            self.grants.pop((client, alias), None)
        elif request.method == "POST" and path == "":
            self.enabled = body["enabled"]
        elif path == "/providers":
            self.providers = sorted(set(self.providers) - {body["name"]}
                                    | ({body["name"]} if body["approved"] else set()))  # fmt: skip
        elif path == "/grants" and not self.deaf:
            self.grants[(body.pop("client"), body.pop("alias"))] = body
        elif path == "/approve":
            self.approved.append((body["client"], body["alias"]))
        return httpx.Response(200, json=self.state())


class Setup:
    def __init__(self, world: World, fake: Fake) -> None:  # noqa: F811
        self.world, self.rt, self.fake = world, world.rt, fake

    async def build(self) -> "Setup":
        await self.world.gateway_at()
        doc = self.rt.store.get("workload", "gateway")
        sealed = self.rt.vault.seal("gw-admin", PASSWORD, label="x", owner="workload/gateway")
        self.rt.store.put("secret", "gw-admin", sealed)
        network = NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=["*.anthropic.com"])
        doc.update(secrets={"GATEWAY_ADMIN_PASSWORD": "gw-admin"},
                   network=network.model_dump(mode="json"))  # fmt: skip
        self.rt.store.put("workload", "gateway", doc)
        self.world.consumer(slots=(AI,), egress=Egress.NONE)
        await self.world.wire()
        return self

    @property
    def key(self) -> str:
        return self.world.stored().wiring[0].key_name

    def params(self, **more: Any) -> dict[str, Any]:
        return {"workload": "guard", "gateway": "gateway", "alias": "local:high",
                "chain": ["codex:default"], **more}  # fmt: skip

    async def allow(self, **more: Any) -> None:
        await emergency.action(self.rt, "emergency.grant", self.params(**more))

    async def look(self) -> list[Any]:
        return await emergency.look(self.rt)

    def audit(self, action: str) -> list[dict[str, Any]]:
        return [e for e in self.rt.audit.entries(limit=500) if e["action"] == action]


@pytest.fixture
def fake(monkeypatch) -> Fake:
    found = Fake()
    monkeypatch.setattr(emergency, "transport", httpx.MockTransport(found))
    return found


@pytest.fixture
async def setup(world, fake) -> Setup:  # noqa: F811
    return await Setup(world, fake).build()


def everywhere(text: Any) -> None:
    for lang in i18n.languages():
        if lang != ENGLISH:
            assert i18n.localize(text, lang) != str(text), (lang, str(text))


async def test_a_grant_is_given_read_back_and_kept_with_the_application(setup):
    await setup.allow()
    assert setup.fake.providers == ["codex"]
    assert setup.fake.grants == {
        (setup.key, "local:high"): {"chain": ["codex:default"], "secrets": "refuse",
                                    "ask_first": False}
    }  # fmt: skip
    assert setup.fake.asked[-1] == ("GET", "")  # read back
    [record] = setup.world.stored().emergency
    assert (record.alias, record.chain, record.gateway) == (
        "local:high",
        ["codex:default"],
        "gateway",
    )
    await setup.allow(chain=["anthropic:m"], secrets="redact", ask_first=True)
    [record] = setup.world.stored().emergency
    assert record.chain == ["anthropic:m"] and record.ask_first


async def test_an_older_gateway_gets_nothing(setup):
    setup.fake.old = True
    with pytest.raises(emergency.Failed) as refused:
        await setup.allow()
    assert (
        str(refused.value) == "This version of AI gateway has no emergency path. Update it first."
    )
    everywhere(refused.value.args[0])
    assert setup.world.stored().emergency == [] and not setup.fake.grants


async def test_a_gateway_that_does_not_show_the_grant_fails_the_job(setup):
    setup.fake.deaf = True
    with pytest.raises(emergency.Failed) as refused:
        await setup.allow()
    assert "does not show the grant" in str(refused.value)
    everywhere(refused.value.args[0])
    assert setup.world.stored().emergency == []


async def test_only_connected_providers_the_gateway_may_reach(setup):
    for chain, said in (
        (["gemini:default"], "gemini is not connected"),
        (["nobody:m"], "nobody is not connected"),
        (["own:m"], "may not reach llm.example.org"),
        (["local:qwen"], "Choose a local model"),
        ([], "Choose a local model"),
    ):
        with pytest.raises(emergency.Failed) as refused:
            await setup.allow(chain=chain)
        assert said in str(refused.value), chain
        everywhere(refused.value.args[0])
    assert not setup.fake.grants and not setup.fake.providers


async def test_only_an_application_with_a_key_of_its_own(setup):
    """Zorec has the shared key, not one of its own: it can never be allowed."""
    for workload in ("gateway", "nobody"):
        with pytest.raises(emergency.Failed):
            await setup.allow(workload=workload)
    assert not setup.fake.grants


async def test_nothing_while_an_older_node_is_there(setup, monkeypatch):
    monkeypatch.setattr(emergency.holdback, "old_nodes", lambda rt, feature: ["old-1"])
    with pytest.raises(emergency.Failed) as refused:
        await setup.allow()
    assert "old-1" in str(refused.value)
    everywhere(refused.value.args[0])


def test_it_is_not_part_of_the_adapter_format():
    with pytest.raises(ValueError, match="emergency"):
        Adapter.model_validate(
            {"id": "x", "name": "X", "version": "1", "description": "d", "emergency": [],
             "services": [{"name": "a", "image": "x/y:1"}]}
        )  # fmt: skip
    assert "emergency" not in Adapter.model_json_schema()["properties"]


async def test_the_preview_says_what_leaves_and_that_the_decision_is_yours(setup):
    for more, sentence in (
        ({}, "A request that seems to hold a password or key is refused. During an outage it "
             "starts by itself."),
        ({"secrets": "redact", "ask_first": True}, "It waits for your approval at every outage."),
    ):  # fmt: skip
        said = emergency.describe_grant(setup.rt.store, setup.params(**more))
        for part in ("Let Guard use the emergency path of AI gateway", "codex:default",
                     "marks as shareable", "leaves this fleet", "under their provider's terms",
                     "the decision is yours", sentence):  # fmt: skip
            assert part in str(said), part
        everywhere(said)


async def test_the_live_backend_runs_the_job(setup):
    backend = actions.LiveBackend(setup.rt.store, {}, {}, {})
    backend.emergency = partial(emergency.action, setup.rt)
    await backend.call("emergency.grant", setup.params())
    assert setup.fake.grants
    await backend.call(
        "emergency.revoke", {"workload": "guard", "gateway": "gateway", "alias": None}
    )
    assert not setup.fake.grants and not setup.fake.providers
    assert setup.world.stored().emergency == []


async def test_while_it_is_in_use_there_is_an_incident_and_the_audit_log_has_both_ends(setup):
    await setup.allow()
    assert await setup.look() == []
    fake = setup.fake
    fake.engine_down, fake.count, fake.to = True, 3, ["codex:default"]
    [found] = await setup.look()
    assert str(found.title) == "AI gateway uses its emergency path"
    assert str(found.detail) == (
        "Since 12:00 UTC the AI gateway has answered 3 requests through codex:default, only "
        "those marked shareable. Everything else gets an error. Change this under "
        "Applications, AI gateway, Emergency path."
    )
    everywhere(found.title)
    everywhere(found.detail)
    await setup.look()
    assert len(setup.audit("emergency.started")) == 1
    fake.engine_down = False
    fake.last = {"since": "2026-11-30T12:00:00Z", "until": "2026-11-30T12:17:00Z", "count": 5}
    assert await setup.look() == []
    [ended] = setup.audit("emergency.ended")
    assert ended["detail"] == {"count": 5, "minutes": 17, "reason": "local_models_back"}
    assert (await emergency.view(setup.rt, "gateway"))["last_recovery_minutes"] == 17
    # Nothing of what the gateway said beyond names and counts is kept anywhere.
    kept = json.dumps([setup.rt.audit.entries(limit=500), setup.rt.store.meta(emergency.SEEN),
                       setup.rt.store.get("workload", "guard")], default=str)  # fmt: skip
    assert CANARY not in kept and PASSWORD not in kept


async def test_a_grant_that_asks_first_waits_for_a_person(setup):
    await setup.allow(ask_first=True)
    setup.fake.engine_down = True
    [waiting] = await setup.look()
    assert str(waiting.title) == "AI gateway waits for you to open its emergency path"
    assert "Guard" in str(waiting.detail)
    everywhere(waiting.title)
    everywhere(waiting.detail)
    await emergency.approve(setup.rt, "gateway", "guard", "local:high", "boss")
    assert setup.fake.approved == [(setup.key, "local:high")]
    [used] = await setup.look()
    assert "uses its emergency path" in str(used.title)
    assert setup.audit("emergency.approve")[0]["actor"] == "boss"


async def test_confirmed_approval_applies_only_to_the_outage_the_person_saw(setup):
    await setup.allow(ask_first=True)
    setup.fake.engine_down = True
    args = {
        "gateway": "gateway",
        "workload": "guard",
        "alias": "local:high",
        "user": "boss",
        "since": "2026-11-30T11:00:00Z",
    }
    with pytest.raises(emergency.Failed, match="The outage changed"):
        await emergency.action(setup.rt, "emergency.approve", args)
    assert not setup.fake.approved
    args["since"] = setup.fake.state()["since"]
    assert await emergency.action(setup.rt, "emergency.approve", args) == {"approved": True}
    assert setup.fake.approved == [(setup.key, "local:high")]


async def test_one_switch_turns_everything_off_and_stays_off(setup):
    await setup.allow()
    done = await emergency.switch(setup.rt, False, "boss")
    assert done == {"on": False, "later": []} and setup.fake.enabled is False
    with pytest.raises(emergency.Failed, match="switched off"):
        await setup.allow(alias="local:low")
    setup.fake.enabled = True  # a gateway restored from before
    await setup.look()
    assert setup.fake.enabled is False
    setup.fake.down = True
    assert (await emergency.switch(setup.rt, True, "boss"))["later"] == ["AI gateway"]
    setup.fake.down = False
    await setup.look()
    assert setup.fake.enabled is True


async def test_the_switch_reaches_an_installed_gateway_without_grants(setup):
    gateway = setup.rt.store.get("workload", "gateway")
    definition = {**(gateway.get("definition") or {}), "actions": [{"id": "emergency-off"}]}
    setup.rt.store.put("workload", "gateway", {**gateway, "definition": definition})
    assert not setup.fake.grants
    await emergency.switch(setup.rt, False, "boss")
    assert setup.fake.enabled is False
    setup.fake.enabled = True
    await setup.look()
    assert setup.fake.enabled is False


async def test_another_key_gets_the_grant_and_the_old_one_loses_it(setup):
    await setup.allow()
    before = setup.key
    await setup.world.wire(rotate=True)
    assert setup.key != before
    await setup.look()
    assert list(setup.fake.grants) == [(setup.key, "local:high")]


async def test_grants_a_person_made_at_the_gateway_are_left_alone(setup):
    await setup.allow()
    setup.fake.grants[("by-hand", "local:low")] = {"chain": ["anthropic:m"], "secrets": "refuse",
                                                   "ask_first": False}  # fmt: skip
    setup.fake.providers = ["anthropic", "codex"]
    await setup.look()
    assert ("by-hand", "local:low") in setup.fake.grants
    assert setup.fake.providers == ["anthropic", "codex"]


async def test_removing_with_the_gateway_away_is_done_when_it_is_back(setup):
    await setup.allow()
    setup.fake.down = True
    done = await emergency.action(
        setup.rt, "emergency.revoke", {"workload": "guard", "gateway": "gateway", "alias": None}
    )
    assert done["later"] and setup.fake.grants and setup.world.stored().emergency == []
    setup.fake.down = False
    await setup.look()
    assert not setup.fake.grants and not setup.fake.providers


async def test_removing_the_application_ends_it(setup):
    """Its key is switched off (retried if need be, as every key), which ends the grant at
    the gateway; OpsTend forgets the decision and tidies a gateway that still holds it."""
    await setup.allow()
    key = setup.key
    setup.world.containers.down.add("gateway")
    fields = await uses.action(setup.rt, "unwire", {"workload": "guard"})
    assert fields["emergency"] == [] and fields["wiring"] == []
    doc = setup.rt.store.get("workload", "guard")
    await setup.rt.write({"op": "put", "kind": "workload", "id": "guard",
                          "data": {**doc, **fields, "state": "removed"}})  # fmt: skip
    assert key in setup.world.gateway.active()  # not switched off yet
    setup.world.containers.down.clear()
    await uses.settle(setup.rt)
    assert key not in setup.world.gateway.active()
    # A gateway that still held it (restored from before) is tidied when it is looked at.
    await setup.rt.write(
        {"op": "meta", "key": emergency.SEEN, "value": '{"gateway": {"tidy": true}}'}
    )
    await setup.look()
    assert not setup.fake.grants


async def test_a_gateway_that_lost_the_path_is_said(setup):
    await setup.allow()
    setup.fake.old = True
    [found] = await setup.look()
    assert str(found.title) == "The emergency path of AI gateway is not as decided"
    assert "has no emergency path" in str(found.detail)
    everywhere(found.title)


async def test_the_page_of_the_gateway(setup):
    await setup.allow()
    seen = await emergency.view(setup.rt, "gateway")
    assert seen["applies"] and seen["supported"] and seen["on"]
    assert [a["name"] for a in seen["apps"]] == ["Guard"]
    assert seen["apps"][0]["grants"][0]["chain"] == ["codex:default"]
    assert [p["class"] for p in seen["providers"]][:2] == ["subscription", "subscription"]
    assert CANARY not in json.dumps(seen) and PASSWORD not in json.dumps(seen)
    assert (await emergency.view(setup.rt, "guard"))["applies"] is False
    setup.fake.old = True
    assert (await emergency.view(setup.rt, "gateway"))["supported"] is False


def test_only_people_decide_and_only_through_its_own_page(setup):
    setup.rt.engine._writer = setup.rt.write  # no cluster runs in this test
    app = build_app(setup.rt)
    admin = Session("t", "boss", "Boss", Role.ADMIN, "c", float("inf"))
    model = Session("t", "boss", "Boss", Role.ADMIN, "c", float("inf"), ai=True)
    operator = Session("t", "op", "Op", Role.OPERATOR, "c", float("inf"))
    allow = {"app": "guard", "alias": "local:high", "chain": ["codex:default"]}
    headers = {"x-csrf-token": "c"}

    def client(session):
        return TestClient(_As(app, session), headers=headers)

    for path, body in (
        ("/api/workloads/gateway/emergency", allow),
        ("/api/workloads/gateway/emergency/approve", {"app": "guard", "alias": "local:high"}),
        ("/api/emergency/switch", {"on": True}),
    ):
        assert client(model).post(path, json=body).status_code == 403, path
    assert client(operator).post("/api/emergency/switch", json={"on": True}).status_code == 403
    assert client(operator).post("/api/emergency/switch", json={"on": False}).status_code == 200
    assert client(admin).post("/api/emergency/switch", json={"on": True}).status_code == 200
    free = {"title": "x", "target": "workload/guard", "reason": "",
            "steps": [{"action": "emergency.grant", "params": setup.params()}]}  # fmt: skip
    assert client(admin).post("/api/jobs", json=free).status_code == 422
    made = client(operator).post("/api/workloads/gateway/emergency", json=allow)
    assert made.status_code == 200, made.text
    job = made.json()
    said = emergency.describe_grant(setup.rt.store, setup.params())
    assert job["title"] == i18n.localize(said, "de") != str(said)  # in their language
    approve = {"fingerprint": job["fingerprint"]}
    assert client(operator).post(f"/api/jobs/{job['id']}/approve", json=approve).status_code == 403
    nothing = client(admin).post(
        "/api/workloads/gateway/emergency", json={**allow, "app": "gateway"}
    )
    assert nothing.status_code == 409


def test_records_survive_a_node_that_does_not_know_them_only_as_far_as_it_reads(setup):
    """An older node ignores the field (it is `Stored`); that is why grants are held back."""
    doc = setup.rt.store.get("workload", "guard")
    doc["emergency"] = [{"alias": "local:high", "chain": ["codex:default"], "gateway": "gateway",
                         "later": "field"}]  # fmt: skip
    assert Workload.model_validate(doc).emergency[0].alias == "local:high"
