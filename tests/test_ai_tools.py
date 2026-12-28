"""OpsTend for AI programs: the tool list, `/mcp` in both generations of the protocol,
and what an AI can never do.
"""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from mcp import Client

from opstend.ai_tools import bridge, catalog, server
from opstend.api.app import build_app
from opstend.api.auth import Role, Session
from opstend.config import Config
from opstend.runtime import Runtime
from settings_jobs import settled

LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
MODERN = "2026-07-28"


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def access(client, name="assistant", role="operator", kind="ai"):
    made = client.post("/api/tokens", json={"name": name, "role": role, "kind": kind, "days": 1})
    assert made.status_code == 201, made.text
    return made.json()["token"]


class Mcp:
    """A client speaking the stateless protocol by hand, as another program would."""

    def __init__(self, client, token):
        self.client, self.token, self.n = client, token, 0

    def send(self, method, params=None, **headers):
        self.n += 1
        meta = {
            "io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        }
        sent = {
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": MODERN,
            "mcp-method": method,
            **({"mcp-name": params["name"]} if params and "name" in params else {}),
            **({"authorization": f"Bearer {self.token}"} if self.token else {}),
            **headers,
        }
        body = {"jsonrpc": "2.0", "id": self.n, "method": method}
        body["params"] = {**(params or {}), "_meta": meta}
        return self.client.post("/mcp", json=body, headers=sent)

    def tools(self):
        return {t["name"]: t for t in self.send("tools/list").json()["result"]["tools"]}

    def call(self, name, /, **arguments):
        response = self.send("tools/call", {"name": name, "arguments": arguments})
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        return result["isError"], result["content"][0]["text"], result.get("structuredContent")


def test_every_tool_is_a_route_of_the_api_and_takes_what_the_route_takes(client):
    schema = client.get("/api/openapi.json").json()
    paths = {p.replace(":path}", "}"): v for p, v in schema["paths"].items()}
    shape = lambda p: "/".join("{}" if x.startswith("{") else x for x in p.split("/"))  # noqa: E731
    by_shape = {shape(p): v for p, v in paths.items()}
    names = [t.name for t in catalog.TOOLS]
    assert len(names) == len(set(names))
    for tool in catalog.TOOLS:
        route = by_shape.get(shape(tool.path), {}).get(tool.method.lower())
        assert route is not None, f"{tool.name}: no route {tool.method} {tool.path}"
        assert tool.changes == (tool.name.startswith("prepare_") or tool.application_access), (
            tool.name
        )
        body = route.get("requestBody", {}).get("content", {}).get("application/json")
        if body is None:
            continue
        ref = body["schema"].get("$ref") or next(
            x["$ref"] for x in body["schema"].get("anyOf", []) if "$ref" in x
        )
        taken = schema["components"]["schemas"][ref.rsplit("/", 1)[1]]
        in_path = {n for n in tool.params if f"{{{n}}}" in tool.path}
        extra = set(tool.params) - in_path - set(taken["properties"])
        assert not extra, f"{tool.name} sends {extra}, which the route does not take"
        needed = set(taken.get("required", [])) - set(tool.fixed)
        assert needed <= set(tool.required), f"{tool.name} must require {needed}"


def test_no_tool_leads_to_an_approval_or_a_secret():
    forbidden = ("approve", "reject", "token", "secret", "password", "session", "users", "run")
    for tool in catalog.TOOLS:
        for word in forbidden:
            assert word not in tool.path.split("/"), f"{tool.name}: {tool.path}"
        if tool.method != "GET":
            assert tool.path in (
                "/api/network/explain",
                # Only prepares a job; the preview shows every policy, an administrator approves.
                "/api/network/sources/{source}/firewall/jobs",
                "/api/publications/preflight",
                "/api/publications/protected-application",
                "/api/publications/jobs/{id}/retry",
                # Only prepares a job; the preview shows who may open the name before/after.
                "/api/publications/{id}/access",
                # Only prepares a job too; the preview shows the rules of the paths before/after.
                "/api/publications/{id}/paths",
                # Only prepares a job; the preview shows the check and the fingerprint before/after.
                "/api/publications/{id}/target-certificate",
                "/api/directory/groups",
                "/api/zorec/agent",
                "/api/workloads/{id}/actions",
                "/api/workloads/{id}/egress",
                "/api/workloads/{id}/settings",
                "/api/catalog/{id}/trial",
                "/api/catalog/{id}/assessment",
                "/api/application-operations",
                "/api/guests/{id}/jobs",
                "/api/rollouts",
                "/api/network/insights/{id}/fix",
                "/api/cluster/host-changes",
                "/api/proxmox/firewall/{cluster}/jobs",
                # Both only prepare a job that a person approves (an administrator).
                # Only prepares a job; the preview shows every value before and after.
                "/api/settings/changes",
                "/api/model-table",
                "/api/model-service/replace",
                # A review on a copy; for an AI the job waits for a person.
                "/api/workloads/{id}/reviews",
                # Subscriptions (#577): each prepares a job or only reads the password
                # manager again; no value goes in or out.
                "/api/workloads",
                "/api/subscriptions/follow/{id}",
                "/api/subscriptions/vault",
                "/api/subscriptions/sync",
            ), "a new route that changes something needs a look at what it can do"


def test_only_an_ai_access_opens_mcp_and_it_opens_nothing_else(client):
    ai, api = access(client), access(client, "script", kind="api")
    assert Mcp(client, ai).send("tools/list").status_code == 200
    assert "prepare_directory_group" not in Mcp(client, ai).tools()
    for wrong in (None, api, "ot_nope_nope"):
        refused = Mcp(client, wrong).send("tools/list")
        assert refused.status_code == 401, wrong
        assert refused.headers["www-authenticate"] == "Bearer"
    # The AI access is refused by the REST API: there it could approve its own job.
    bare = TestClient(client.app)
    for path in ("/api/hosts", "/api/jobs"):
        answer = bare.get(path, headers={"authorization": f"Bearer {ai}"})
        assert answer.status_code == 401 and "/mcp" in answer.json()["detail"]
    # A signed-in browser session does not open /mcp either: no cookie, only the token.
    assert Mcp(client, None).send("tools/list").status_code == 401
    assert Mcp(client, ai).send("tools/list", origin="https://evil.example").status_code == 403
    assert Mcp(client, ai).send("tools/list", origin="http://testserver").status_code == 200
    made = client.post("/api/tokens", json={"name": "big", "role": "admin", "kind": "ai"})
    assert made.status_code == 422


@pytest.mark.parametrize("version", LEGACY)
def test_programs_of_the_earlier_protocol_work(client, version):
    headers = {
        "accept": "application/json, text/event-stream",
        "authorization": f"Bearer {access(client)}",
    }
    hello = {
        "protocolVersion": version,
        "capabilities": {},
        "clientInfo": {"name": "old", "version": "1"},
    }
    first = client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": hello},
    )
    assert first.status_code == 200, first.text
    assert first.json()["result"]["protocolVersion"] == version
    headers["mcp-protocol-version"] = version
    listed = client.post(
        "/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    assert "fleet_overview" in {t["name"] for t in listed.json()["result"]["tools"]}
    called = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "fleet_overview", "arguments": {}},
        },
    )
    assert called.json()["result"]["structuredContent"]["result"]["counts"]["hosts"] == 5


def test_the_current_protocol_looks_and_narrows(client):
    mcp = Mcp(client, access(client))
    discovered = mcp.send("server/discover").json()["result"]
    assert MODERN in discovered["supportedVersions"]
    tools = mcp.tools()
    assert tools["list_systems"]["annotations"]["readOnlyHint"] is True
    assert tools["prepare_application_action"]["annotations"]["readOnlyHint"] is False
    failed, _, found = mcp.call("list_systems", limit=2)
    assert not failed and found["result"]["total"] == 5 and len(found["result"]["entries"]) == 2
    name = found["result"]["entries"][1]["name"]
    failed, _, narrowed = mcp.call("list_systems", search=name.upper())
    assert not failed and [h["name"] for h in narrowed["result"]["entries"]] == [name]
    failed, text, _ = mcp.call("get_system", id=found["result"]["entries"][0]["id"])
    assert not failed, text
    failed, text, _ = mcp.call("explain_network_path", src="a-system", dst="another")
    assert not failed, text


def test_long_lists_come_shortened_the_most_urgent_first_with_the_total(client):
    mcp = Mcp(client, access(client))

    def listed():
        return client.get("/api/security").json()["findings"]

    # The demo still finds things while this runs: compare only what was asked for while
    # the list stood still.
    for _ in range(100):
        everything = listed()
        found = mcp.call("security_findings", limit=2)[2]["result"]
        if listed() == everything:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the list of findings never stood still")
    assert found["findings"] == everything[:2] and found["findings_total"] == len(everything)


def test_a_viewer_sees_no_tool_that_prepares_and_cannot_call_one(client):
    mcp = Mcp(client, access(client, role="viewer"))
    assert not [n for n in mcp.tools() if n.startswith("prepare_")]
    failed, text, _ = mcp.call("prepare_update_rollout")
    assert failed and "no tool" in text


def test_a_prepared_job_waits_for_a_person_and_everything_is_noted(client):
    mcp = Mcp(client, access(client))
    guests = mcp.call("list_vms_and_containers", search="photos")[2]["result"]["entries"]
    failed, text, found = mcp.call(
        "prepare_vm_or_container_action",
        id=guests[0]["id"],
        action="power",
        params={"action": "shutdown"},
    )
    assert not failed, text
    job = found["result"]
    assert job["state"] == "awaiting_approval" and job["requested_by"] == "ai:assistant"
    asyncio.run(asyncio.sleep(0.2))
    assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "awaiting_approval"
    noted = [
        e
        for e in client.rt.audit.entries()
        if e["action"] == "ai.tool" and e["actor"] == "ai:assistant"
    ]
    assert {e["target"] for e in noted} >= {"tool/prepare_vm_or_container_action"}


def test_even_a_forged_tool_cannot_approve(client):
    """Defence in depth: should a tool for approving ever slip in, the route refuses."""
    job = client.post("/api/rollouts", json={}).json()
    session = Session("", "ai:x", "x", Role.OPERATOR, "", 0, lang="en", ai=True)
    for what in ("approve", "reject"):
        forged = catalog.Tool(
            "forged",
            "x",
            "x",
            "POST",
            "/api/jobs/{id}/" + what,
            params={"id": {"type": "string"}, "fingerprint": {"type": "string"}},
        )
        with pytest.raises(bridge.ToolError, match=r"403.*A person approves"):
            asyncio.run(
                bridge.call(
                    client.app,
                    session,
                    forged,
                    {"id": job["id"], "fingerprint": job["fingerprint"]},
                )
            )
    assert client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "awaiting_approval"


def test_an_ai_session_cannot_touch_how_people_sign_in(client):
    session = Session("", "demo", "Demo", Role.ADMIN, "", 0, ai=True)
    forged = catalog.Tool("forged", "x", "x", "POST", "/api/tokens", params={"name": {}})
    with pytest.raises(bridge.ToolError, match="403"):
        asyncio.run(bridge.call(client.app, session, forged, {"name": "mine"}))


def test_ids_cannot_leave_their_place_in_the_address():
    tool = catalog.BY_NAME["get_application"]
    for bad in ("../tokens", "a/b", "..", "."):
        with pytest.raises(bridge.ToolError, match="not an id"):
            bridge.request_for(tool, {"id": bad})
    assert bridge.request_for(tool, {"id": "a?x=1#y"})[0] == "/api/workloads/a%3Fx%3D1%23y"
    with pytest.raises(bridge.ToolError, match="unknown argument"):
        bridge.request_for(tool, {"id": "a", "approve": True})
    for elsewhere in ("//evil.example/api/x", "https://evil.example/api/x", "/api/../x", "/other"):
        assert not bridge.OWN_PATH.fullmatch(elsewhere), elsewhere


def test_zorec_answers_other_programs(client):
    failed, text, found = Mcp(client, access(client, role="viewer")).call(
        "ask_zorec", question="Are there updates?"
    )
    assert not failed, text
    assert "update" in found["result"]["text"].lower()


def test_a_result_too_large_to_read_is_cut_and_says_so():
    text = bridge.as_text({"x": "y" * (bridge.MAX_ANSWER * 2)})
    assert len(text) < bridge.MAX_ANSWER + 200 and "search or limit" in text


def test_the_server_also_works_inside_the_process(client):
    """How Zorec uses it: no network, the session bound to the server."""
    session = Session("", "demo", "Demo", Role.VIEWER, "", 0, ai=True)

    async def run():
        inside = server.build(client.app, lambda _ctx: session, tools=catalog.FOR_ZOREC)
        async with Client(inside) as mcp:
            names = {t.name for t in (await mcp.list_tools()).tools}
            result = await mcp.call_tool("list_systems", {"limit": 1})
        return names, result

    names, result = asyncio.run(run())
    assert "ask_zorec" not in names and "list_systems" in names
    assert not result.is_error and json.loads(result.content[0].text)["total"] == 5


def test_a_machine_that_only_carries_out_serves_no_ai(client, monkeypatch):
    token = access(client)
    monkeypatch.setattr(type(client.rt), "restricted", property(lambda _self: True))
    monkeypatch.setattr(client.rt, "controller_urls", lambda: ["https://home:8443"])
    refused = Mcp(client, token).send("tools/list")
    assert refused.status_code == 403 and "https://home:8443" in refused.json()["detail"]


def test_scoped_host_change_through_http_and_mcp(client):
    node_id = "node-pi-sensor"
    grant = {"operation": "edit", "target": node_id}
    payload = {**grant, "name": "renamed-sensor"}
    endpoint = "/api/cluster/host-changes"
    plain = access(client, name="unscoped", kind="api")
    assert (
        client.post(
            endpoint, json=payload, headers={"Authorization": f"Bearer {plain}"}
        ).status_code
        == 403
    )
    assert "prepare_host_change" not in Mcp(client, access(client, name="ordinary")).tools()

    api_token = client.post(
        "/api/tokens",
        json={"name": "host-script", "role": "operator", "host_grants": [grant]},
    ).json()["token"]
    preview = client.post(endpoint, json=payload, headers={"Authorization": f"Bearer {api_token}"})
    assert preview.status_code == 200, preview.text
    assert preview.json()["state"] == "awaiting_approval"
    assert client.rt.store.get("node", node_id)["name"] != payload["name"]

    settled(client, client.post("/api/policy/preset", json={"preset": "full"}))
    policy = client.get("/api/policy").json()
    policy["window"].update(
        days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        start="00:00:00",
        duration_minutes=1440,
        timezone="UTC",
    )
    assert settled(client, client.put("/api/policy", json=policy)).status_code == 200
    ai_token = client.post(
        "/api/tokens",
        json={"name": "host-agent", "role": "operator", "kind": "ai", "host_grants": [grant]},
    ).json()["token"]
    mcp = Mcp(client, ai_token)
    assert "prepare_host_change" in mcp.tools()
    failed, text, _ = mcp.call("prepare_host_change", **{**payload, "target": "node-nuc-c"})
    assert failed and "grant" in text
    failed, text, result = mcp.call("prepare_host_change", **payload)
    assert not failed, text
    job_id = result["result"]["id"]
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        if job["state"] == "succeeded":
            break
        time.sleep(0.02)
    assert job["state"] == "succeeded", (
        job["state"],
        job["message"],
        job["not_before"],
        job["approved_by"],
    )
    assert job["approved_by"] == "policy"
    assert client.rt.store.get("node", node_id)["name"] == payload["name"]


def test_scoped_application_maintenance_and_retries(client):
    path = "/api/application-operations"
    grant = {"application": "kuma", "operation": "stop"}
    request = {**grant, "request_id": "stop-kuma-2026-01"}
    unscoped = access(client, name="application-unscoped", kind="api")
    refused = client.post(path, json=request, headers={"Authorization": f"Bearer {unscoped}"})
    assert refused.status_code == 403

    def token(kind):
        made = client.post(
            "/api/tokens",
            json={"name": f"app-{kind}", "kind": kind, "application_grants": [grant]},
        )
        assert made.status_code == 201, made.text
        return made.json()

    scoped = token("api")
    headers = {"Authorization": f"Bearer {scoped['token']}"}
    preview = client.post(path, json=request, headers=headers)
    assert preview.status_code == 200 and preview.json()["state"] == "awaiting_approval"
    assert (
        client.post(path, json={**request, "operation": "restart"}, headers=headers).status_code
        == 403
    )
    assert (
        client.post(
            "/api/workloads/kuma/actions", json={"action": "stop"}, headers=headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/jobs/{preview.json()['id']}/approve", json={}, headers=headers
        ).status_code
        == 403
    )
    assert client.delete(f"/api/tokens/{scoped['id']}").status_code == 200
    assert client.post(path, json=request, headers=headers).status_code == 401

    settled(client, client.post("/api/policy/preset", json={"preset": "full"}))
    policy = client.get("/api/policy").json()
    policy["require_backup_before_disruptive"] = False
    policy["window"].update(
        days=["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
        start="00:00:00",
        duration_minutes=1440,
        timezone="UTC",
    )
    assert settled(client, client.put("/api/policy", json=policy)).status_code == 200
    mcp = Mcp(client, token("ai")["token"])
    assert "prepare_application_action" not in mcp.tools()
    failed, text, result = mcp.call("request_application_operation", **request)
    assert not failed, text
    job_id = result["result"]["id"]
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()["job"]
        if job["state"] == "succeeded":
            break
        time.sleep(0.02)
    assert job["state"] == "succeeded" and job["approved_by"] == "policy", job
    assert client.rt.store.get("workload", "kuma")["state"] == "stopped"
    failed, text, retry = mcp.call("request_application_operation", **request)
    assert not failed and retry["result"]["id"] == job_id, text
    failed, text, retry = mcp.call(
        "request_application_operation", **{**request, "request_id": "stop-kuma-2026-02"}
    )
    assert not failed and retry["result"]["state"] == "awaiting_approval", text


def test_configuration_grant_is_limited_to_named_plain_settings(client):
    made = client.post(
        "/api/tokens",
        json={
            "name": "settings-agent",
            "kind": "ai",
            "application_grants": [
                {"application": "mqtt-broker", "operation": "configure", "fields": ["username"]}
            ],
        },
    )
    assert made.status_code == 201, made.text
    mcp = Mcp(client, made.json()["token"])
    request = {
        "application": "mqtt-broker",
        "operation": "configure",
        "request_id": "settings-mqtt-001",
    }
    for settings in ({"password": "hidden"}, {"allow_anonymous": True}, {"username": False}):
        failed, detail, _ = mcp.call("request_application_operation", **request, settings=settings)
        assert failed, detail
    failed, detail, result = mcp.call(
        "request_application_operation", **request, settings={"username": "test-client"}
    )
    assert not failed, detail
    assert result["result"]["state"] == "awaiting_approval"
    job = result["result"]
    assert job["steps"][0]["params"]["settings"] == {"username": "test-client"}


def test_an_ai_can_neither_start_a_waiting_job_nor_move_an_approved_one(client):
    """#442: the start route approves a waiting job; an AI session never may, nor move one
    the policy approved."""
    waiting = client.post("/api/rollouts", json={}).json()
    session = Session("", "ai:x", "x", Role.ADMIN, "", 0, lang="en", ai=True)
    start = catalog.Tool(
        "forged", "x", "x", "POST", "/api/jobs/{id}/start",
        params={"id": {"type": "string"}, "when": {"type": "string"},
                "fingerprint": {"type": "string"}},
    )  # fmt: skip
    with pytest.raises(bridge.ToolError, match=r"403.*A person approves"):
        asyncio.run(bridge.call(client.app, session, start,
                                {"id": waiting["id"], "when": "now",
                                 "fingerprint": waiting["fingerprint"]}))  # fmt: skip
    after = client.get(f"/api/jobs/{waiting['id']}").json()["job"]
    assert after["state"] == "awaiting_approval" and after["approved_by"] is None


def test_an_ai_prepares_an_update_review_and_reads_it_but_a_person_starts_it(client):
    rt = client.rt
    mcp = Mcp(client, access(client))
    tools = mcp.tools()
    assert {"list_update_reviews", "get_update_review", "prepare_update_review"} <= set(tools)
    failed, text, found = mcp.call("prepare_update_review", id="mqtt-broker")
    assert not failed, text
    job = client.get(f"/api/jobs/{found['result']['job']}").json()["job"]
    assert job["state"] == "awaiting_approval" and job["requested_by"] == "ai:assistant"
    assert job["steps"][0]["action"] == "app.update.review"
    # Nothing is reviewed until a person approves the job.
    failed, text, found = mcp.call("list_update_reviews", id="mqtt-broker")
    assert not failed and found["result"]["entries"] == []
    approved = client.post(f"/api/jobs/{job['id']}/approve",
                           json={"fingerprint": job["fingerprint"]})  # fmt: skip
    assert approved.status_code == 200, approved.text
    for _ in range(100):
        listed = mcp.call("list_update_reviews", id="mqtt-broker")[2]["result"]["entries"]
        if listed and listed[0]["state"] == "passed":
            break
        asyncio.run(asyncio.sleep(0.05))
    assert listed and "probes" not in listed[0]
    failed, text, found = mcp.call("get_update_review", id="mqtt-broker", review=listed[0]["id"])
    assert not failed and found["result"]["id"] == listed[0]["id"] and "probes" in found["result"]
    assert rt.store.get("update_review", listed[0]["id"]) is not None
