"""Zorec for other AI agents: `ask_zorec` over MCP and Zorec as an A2A agent. The access
decides what Zorec sees and prepares; a person approves; everything is limited and noted.
"""

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.zorec import agents, assistant
from opstend.zorec.providers import ProviderConfig, Reply, ToolCall
from opstend.zorec.settings import Capability
from settings_jobs import settled

MODERN = "2026-07-28"


class Model:
    """A scripted model that can call tools."""

    def __init__(self, *script, local=True):
        self.config = ProviderConfig(
            id="lab",
            label="Lab",
            kind="openai",
            url="http://model/v1",
            model="m",
            context_tokens=64000,
            local=local,
        )
        self.script, self.chats = list(script), []

    @property
    def model(self):
        return self.config.model

    async def models(self):
        return [self.model]

    async def chat(self, system, messages, tools, max_tokens=None):
        self.chats.append({"system": system, "messages": list(messages), "tools": tools})
        step = self.script.pop(0) if self.script else Reply("Nothing more.", "m")
        return step(self.chats[-1]) if callable(step) else step

    async def complete(self, system, messages, max_tokens=None):
        return Reply("from the snapshot", self.model)


def asks(name, arguments):
    return Reply("", "m", tool_calls=[ToolCall("c1", name, arguments)])


@pytest.fixture
def client(monkeypatch):
    assistant._no_tools.clear()
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]

        def use(model):
            monkeypatch.setattr(type(rt), "provider", property(lambda _self: model))

        c.use = use  # type: ignore[attr-defined]
        yield c


def access(client, name="hermes", role="operator"):
    made = client.post("/api/tokens", json={"name": name, "role": role, "kind": "ai", "days": 1})
    assert made.status_code == 201, made.text
    return made.json()["token"]


def mcp(client, token, name, agent="hermes-agent", **arguments):
    """One tool call in the current MCP protocol, as another program sends it."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": agent, "version": "0.23.3"},
    }
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments, "_meta": meta},
        },
        headers={
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": MODERN,
            "mcp-method": "tools/call",
            "mcp-name": name,
            "authorization": f"Bearer {token}",
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    return result["isError"], result["content"][0]["text"], result.get("structuredContent")


def a2a(client, token, method, params=None, version="1.0"):
    headers = {"authorization": f"Bearer {token}"} if token else {}
    if version:
        headers["a2a-version"] = version
    return client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}},
        headers=headers,
    )


def say(text, context=None):
    message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": text}]}
    if context:
        message["contextId"] = context
    return {"message": message}


def photos(client):
    return next(g for g in client.get("/api/guests").json() if g["name"] == "photos")


def shutdown(client):
    arguments = {"id": photos(client)["id"], "action": "power", "params": {"action": "shutdown"}}
    return asks("prepare_vm_or_container_action", {**arguments, "label": "Shut photos down"})


def jobs(client):
    return {j["id"]: j for j in client.get("/api/jobs").json()}


def noted(client, action="zorec.agent"):
    return [e for e in client.rt.audit.entries() if e["action"] == action]


# -- MCP: ask_zorec -----------------------------------------------------------------


def test_a_task_becomes_jobs_that_wait_for_a_person_and_the_question_is_noted(client):
    token = access(client)
    model = Model(shutdown(client), Reply("I prepared shutting photos down.", "m"))
    client.use(model)
    before = set(jobs(client))
    failed, text, found = mcp(
        client, token, "ask_zorec", question="Shut photos down, please", prepare=True
    )
    assert not failed, text
    result = found["result"]
    assert result["mode"] == "prepare"
    (job,) = result["jobs"]
    assert job["state"] == "awaiting_approval" and job["url"].endswith(f"/#/jobs/{job['id']}")
    # Zorec's words, then what really happened, written from the results.
    said, facts = result["text"].split("\n\n")
    assert said == "I prepared shutting photos down."
    assert facts.startswith("Prepared, each waiting until a person approves it in OpsTend:")
    assert job["url"] in facts
    # The model read the real result of its call: the job's id.
    assert f"Prepared job {job['id']}" in str(model.chats[1]["messages"])
    assert "approves it in OpsTend" in result["approval"]
    made = jobs(client)
    assert set(made) - before == {job["id"]}
    assert made[job["id"]]["requested_by"] == "ai:hermes"
    # Zorec was told that it answers a program, and that its jobs wait for a person.
    assert "another AI program" in model.chats[0]["system"]
    assert "waits until a person approves" in model.chats[0]["system"]
    # It has no app and no shell here.
    names = {t.name for t in model.chats[0]["tools"]}
    app = {"open_page", "page_mark", "page_invoke", "page_describe", "show_diagram"}
    assert not names & (app | {"propose_command"})
    (entry,) = noted(client)
    assert entry["actor"] == "ai:hermes"
    assert entry["detail"]["access"] == "hermes"
    assert entry["detail"]["agent"] == "hermes-agent 0.23.3"
    assert entry["detail"]["via"] == "mcp"
    assert entry["detail"]["jobs"] == [job["id"]] and entry["detail"]["model"] == "m"


def test_the_access_cannot_approve_what_zorec_prepared(client):
    token = access(client)
    client.use(Model(shutdown(client), Reply("Prepared.", "m")))
    job = mcp(client, token, "ask_zorec", question="Shut photos down", prepare=True)[2]["result"][
        "jobs"
    ][0]
    bare = TestClient(client.app)
    refused = bare.post(
        f"/api/jobs/{job['id']}/approve", json={}, headers={"authorization": f"Bearer {token}"}
    )
    assert refused.status_code == 401
    assert jobs(client)[job["id"]]["state"] == "awaiting_approval"


def test_without_prepare_a_change_is_only_proposed(client):
    token = access(client)
    client.use(Model(Reply("Restarting would help.", "m")))
    before = set(jobs(client))
    failed, text, found = mcp(client, token, "ask_zorec", question="Why is photos slow?")
    assert not failed, text
    assert found["result"]["mode"] == "read" and found["result"]["jobs"] == []
    assert set(jobs(client)) == before


def test_a_look_only_access_never_prepares_and_says_where_a_person_can(client):
    """Found live: a viewer's answer invited a confirmation it could not act on."""
    token = access(client, "reader", role="viewer")
    guest = photos(client)
    model = Model(shutdown(client), Reply("Shutting photos down needs a person.", "m"))
    client.use(model)
    before = set(jobs(client))
    failed, text, found = mcp(client, token, "ask_zorec", question="Shut photos down", prepare=True)
    assert not failed, text
    result = found["result"]
    assert result["mode"] == "read" and result["jobs"] == []
    assert set(jobs(client)) == before
    # Zorec was told, and the call only recorded what a person could do.
    assert "may only look" in model.chats[0]["system"]
    assert "Never ask for a confirmation" in model.chats[0]["system"]
    assert "Recorded as a proposal" in str(model.chats[1]["messages"])
    (proposal,) = result["proposals"]
    page = f"http://testserver/#/guests/{guest['id']}"
    assert proposal["not_prepared"] == "This access may only look." and proposal["page"] == page
    assert result["text"].endswith(
        "Nothing was prepared, and nothing has changed.\nNot prepared:\n"
        f"- Shut photos down: This access may only look. A person can do it on its page in "
        f"OpsTend: {page}"
    )


def test_a_look_only_access_is_told_so_even_without_a_proposal(client):
    token = access(client, "reader", role="viewer")
    client.use(Model(Reply("Photos runs on host-b.", "m")))
    result = mcp(client, token, "ask_zorec", question="Restart photos", prepare=True)[2]["result"]
    assert result["text"] == (
        "Photos runs on host-b.\n\nNothing was prepared, and nothing has changed.\n"
        "This access may only look. A person can make changes in OpsTend: http://testserver/#/"
    )


def test_the_answer_never_claims_a_job_that_was_not_prepared(client):
    """Found live: the model called the tool with a name nobody has and then said it had
    prepared the job. The text an agent acts on comes from the results instead."""
    token = access(client)
    wrong = asks("prepare_application_action", {"id": "Nobody", "action": "restart"})
    model = Model(wrong, Reply("I've prepared a job to restart the application Nobody.", "m"))
    client.use(model)
    before = set(jobs(client))
    result = mcp(client, token, "ask_zorec", question="Restart Nobody.", prepare=True)[2]["result"]
    assert result["jobs"] == [] and set(jobs(client)) == before
    assert "I've prepared" not in result["text"]
    assert result["text"] == (
        "Nothing was prepared, and nothing has changed.\nNot prepared:\n"
        "- Prepare an application action: Workload not found"
    )
    (proposal,) = result["proposals"]
    assert proposal["not_prepared"] == "Workload not found"
    # The model read the failure, so it could have looked the id up and tried again.
    assert "Not prepared: Workload not found" in str(model.chats[1]["messages"])
    assert "approval" not in result


def test_a_question_with_prepare_says_that_nothing_was_prepared(client):
    token = access(client)
    client.use(Model(Reply("All is well.", "m")))
    result = mcp(client, token, "ask_zorec", question="How are we?", prepare=True)[2]["result"]
    assert result["text"] == "All is well.\n\nNothing was prepared, and nothing has changed."


def test_a_model_may_name_an_application_or_vm_instead_of_its_id(client):
    """Found live: the model used the name `Whoami` for the application `whoami`."""
    token = access(client)
    by_name = asks("prepare_application_action", {"id": "uptime KUMA", "action": "restart"})
    client.use(Model(by_name, Reply("Prepared.", "m")))
    result = mcp(client, token, "ask_zorec", question="Restart Uptime Kuma", prepare=True)[2][
        "result"
    ]
    (job,) = result["jobs"]
    assert jobs(client)[job["id"]]["state"] == "awaiting_approval"
    assert result["proposals"] == []
    # The same holds for Zorec's buttons in the app and for any caller of the API.
    shut = {"action": "power", "params": {"action": "shutdown"}}
    made = client.post("/api/guests/PHOTOS/jobs", json=shut)
    assert made.status_code == 200, made.text
    assert made.json()["target"] == photos(client)["id"]
    assert (
        client.post("/api/workloads/Uptime Kuma/actions", json={"action": "restart"}).status_code
        == 200
    )


def test_proposals_from_the_rules_say_why_they_were_not_prepared(client):
    """Without a model the rules answer; a viewer that asks for jobs is told it may only look."""
    token = access(client, "reader", role="viewer")
    failed, text, found = mcp(
        client, token, "ask_zorec", question="Are there updates?", prepare=True
    )
    assert not failed, text
    result = found["result"]
    assert result["source"] == "rules" and "update" in result["text"].lower()
    for proposal in result["proposals"]:
        assert proposal["not_prepared"] == "This access may only look."
    assert all(link["url"].startswith("http://testserver/") for link in result["links"])


def test_the_annotation_says_ask_zorec_may_prepare(client):
    token = access(client)
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={
            "accept": "application/json, text/event-stream",
            "authorization": f"Bearer {token}",
            "mcp-protocol-version": "2025-11-25",
        },
    )
    tools = {t["name"]: t for t in response.json()["result"]["tools"]}
    assert tools["ask_zorec"]["annotations"]["readOnlyHint"] is False
    assert "prepare" in tools["ask_zorec"]["inputSchema"]["properties"]


def test_the_operator_can_turn_answering_agents_off(client):
    token = access(client)
    settings = client.get("/api/zorec/settings").json()["settings"]
    settings["capabilities"][Capability.AGENTS] = False
    assert (
        settled(client, client.put("/api/zorec/settings", json={"settings": settings})).status_code
        == 200
    )
    failed, text, _ = mcp(client, token, "ask_zorec", question="What is going on?")
    assert failed and "403" in text and "does not answer other AI programs" in text
    # Tools of OpsTend itself still work: only Zorec's answers are off.
    assert not mcp(client, token, "fleet_overview")[0]


def test_settings_stored_before_the_permission_existed_keep_answering(client):
    stored = client.rt.ai.model_dump(mode="json")
    del stored["capabilities"]["agents"]
    from opstend.zorec.settings import AISettings

    assert AISettings.model_validate(stored).allowed(Capability.AGENTS)


def test_zorec_never_uses_a_model_outside_the_network_without_permission(client, monkeypatch):
    """The provider chosen in the settings leaves the network, and sending data out is
    not allowed: Zorec answers with rules, the cloud model is never asked."""
    cloud = Model(Reply("from the cloud", "m"), local=False)
    ai = client.rt.ai.model_copy(deep=True)
    ai.enabled, ai.providers, ai.active = True, [cloud.config], "lab"
    ai.capabilities[Capability.EXTERNAL] = False
    monkeypatch.setattr(client.rt, "provider_for", lambda _cfg: cloud)
    monkeypatch.setattr(type(client.rt), "ai", property(lambda _self: ai))
    token = access(client)
    failed, text, found = mcp(client, token, "ask_zorec", question="Are there updates?")
    assert not failed, text
    assert found["result"]["source"] == "rules" and cloud.chats == []
    ai.capabilities[Capability.EXTERNAL] = True
    found = mcp(client, token, "ask_zorec", question="Tell me a story about my machines")[2]
    assert found["result"]["source"] == "model" and cloud.chats


def test_each_access_has_a_limit(monkeypatch):
    monkeypatch.setattr(agents, "QUESTIONS", 2)
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        one, other = access(c, "one"), access(c, "other")
        assert not mcp(c, one, "ask_zorec", question="Are there updates?")[0]
        assert not mcp(c, one, "ask_zorec", question="Are there updates?")[0]
        failed, text, _ = mcp(c, one, "ask_zorec", question="Are there updates?")
        assert failed and "429" in text and "at most 2 questions" in text
        assert not mcp(c, other, "ask_zorec", question="Are there updates?")[0]


def test_people_and_programs_each_have_their_own_way(client):
    refused = client.post("/api/zorec/agent", json={"question": "Hi"})
    assert refused.status_code == 403 and "for AI programs" in refused.json()["detail"]


# -- A2A ------------------------------------------------------------------------------


def test_the_agent_card_follows_a2a(client):
    found = client.get("/.well-known/agent-card.json")
    assert found.status_code == 200 and "max-age" in found.headers["cache-control"]
    card = found.json()
    for field in (
        "name",
        "description",
        "supportedInterfaces",
        "version",
        "capabilities",
        "defaultInputModes",
        "defaultOutputModes",
        "skills",
    ):
        assert card[field], field
    assert card["supportedInterfaces"] == [
        {"url": "http://testserver/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
    ]
    assert card["capabilities"] == {"streaming": False, "pushNotifications": False}
    assert card["securitySchemes"]["opstend"]["httpAuthSecurityScheme"]["scheme"] == "Bearer"
    assert card["securityRequirements"] == [{"schemes": {"opstend": {"list": []}}}]
    for skill in card["skills"]:
        assert {"id", "name", "description", "tags"} <= set(skill)


def test_a2a_needs_an_ai_access_and_version_1_0(client):
    token, script = access(client), access_api(client)
    assert a2a(client, None, "SendMessage", say("Hi")).status_code == 401
    assert a2a(client, script, "SendMessage", say("Hi")).status_code == 401
    old = a2a(client, token, "SendMessage", say("Hi"), version=None).json()
    assert old["error"]["code"] == -32009
    assert a2a(client, token, "SendMessage", say("Hi"), version="1.0").status_code == 200
    foreign = client.post(
        "/a2a",
        json={"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": "x"}},
        headers={
            "authorization": f"Bearer {token}",
            "a2a-version": "1.0",
            "origin": "https://evil.example",
        },
    )
    assert foreign.status_code == 403


def access_api(client):
    made = client.post("/api/tokens", json={"name": "script", "role": "operator", "kind": "api"})
    return made.json()["token"]


def test_a2a_hands_zorec_a_task_and_keeps_the_conversation(client):
    token = access(client, "zorec-peer")
    model = Model(shutdown(client), Reply("Prepared shutting photos down.", "m"))
    client.use(model)
    answer = a2a(client, token, "SendMessage", say("Shut photos down", context="c-1")).json()
    task = answer["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED" and task["contextId"] == "c-1"
    text, data = task["artifacts"][0]["parts"]
    assert text["text"].startswith("Prepared shutting photos down.")
    assert "each waiting until a person approves it in OpsTend" in text["text"]
    (job,) = data["data"]["jobs"]
    assert jobs(client)[job["id"]]["state"] == "awaiting_approval"
    assert jobs(client)[job["id"]]["requested_by"] == "ai:zorec-peer"
    assert noted(client)[0]["detail"]["via"] == "a2a"
    # The next message of the same conversation brings the earlier turn along.
    model.script = [Reply("It is still waiting for approval.", "m")]
    again = a2a(client, token, "SendMessage", say("And now?", context="c-1")).json()
    assert again["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    sent = [m["content"] for m in model.chats[-1]["messages"] if isinstance(m.get("content"), str)]
    assert "Shut photos down" in sent and any(s.startswith("Prepared shutting") for s in sent)
    # Tasks can be read back by the same access, and by nobody else.
    got = a2a(client, token, "GetTask", {"id": task["id"], "historyLength": 0}).json()
    assert got["result"]["id"] == task["id"] and got["result"]["history"] == []
    listed = a2a(client, token, "ListTasks", {"contextId": "c-1"}).json()["result"]
    assert listed["totalSize"] == 2 and "artifacts" not in listed["tasks"][0]
    other = access(client, "other")
    assert a2a(client, other, "GetTask", {"id": task["id"]}).json()["error"]["code"] == -32001
    assert a2a(client, token, "CancelTask", {"id": task["id"]}).json()["error"]["code"] == -32002


def test_a2a_says_clearly_what_it_does_not_do(client):
    token = access(client)
    for method, code in (
        ("SendStreamingMessage", -32004),
        ("SubscribeToTask", -32004),
        ("CreateTaskPushNotificationConfig", -32003),
        ("GetExtendedAgentCard", -32007),
        ("Approve", -32601),
    ):
        assert a2a(client, token, method, say("x")).json()["error"]["code"] == code, method
    nothing = {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"url": "x"}]}}
    assert a2a(client, token, "SendMessage", nothing).json()["error"]["code"] == -32005
    agent = {"message": {"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "x"}]}}
    assert a2a(client, token, "SendMessage", agent).json()["error"]["code"] == -32602


def test_a2a_refusals_are_tasks_or_http_429(client, monkeypatch):
    token = access(client)
    settings = client.get("/api/zorec/settings").json()["settings"]
    settings["capabilities"][Capability.AGENTS] = False
    settled(client, client.put("/api/zorec/settings", json={"settings": settings}))
    task = a2a(client, token, "SendMessage", say("Hi")).json()["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_REJECTED"
    assert "does not answer other AI programs" in task["status"]["message"]["parts"][0]["text"]
    settings["capabilities"][Capability.AGENTS] = True
    settled(client, client.put("/api/zorec/settings", json={"settings": settings}))
    monkeypatch.setattr(agents.Limiter, "allow", lambda _self, _key: False)
    limited = a2a(client, token, "SendMessage", say("Hi"))
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"


def test_repository_addresses_are_found_in_linear_time():
    """Agents send long texts; finding a repository address must not backtrack: the
    work grows only with the length (CPU time, see growth).
    """
    from growth import LINEAR_AT_MOST, cpu_seconds, exponent
    from opstend.zorec.assistant import repository

    assert repository("deploy https://github.com/a/b please") == "https://github.com/a/b"
    assert repository("use https://example.org/x/y.git now") == "https://example.org/x/y.git"
    assert repository("https://example.org/a.git/tree/main") == "https://example.org/a.git"
    assert repository("https://github.com/a/b?token=bogus") == "https://github.com/a/b"
    assert repository("https://u:bogus@github.com/a/b.git") is None
    assert repository("https://example.org/nothing") is None
    assert repository("http://" * 50_000) is None
    assert exponent(repository, lambda n: "http://" * n, 50_000) < LINEAR_AT_MOST
    assert cpu_seconds(lambda: repository("http://" * 50_000), repeat=3) < 1


def test_zorec_submits_host_requests_with_scoped_rest_and_mcp_access(client):
    node_id = "node-pi-sensor"
    grant = {"operation": "edit", "target": node_id}
    for kind in ("api", "ai"):
        made = client.post(
            "/api/tokens",
            json={
                "name": f"host-{kind}",
                "role": "operator",
                "kind": kind,
                "host_grants": [grant],
            },
        )
        assert made.status_code == 201, made.text
        token = made.json()["token"]
        client.use(
            Model(
                asks("prepare_host_change", {**grant, "name": f"renamed-{kind}"}),
                Reply("Host change requested.", "m"),
            )
        )
        body = {"question": "Rename the sensor node", "prepare": True}
        if kind == "api":
            response = client.post(
                "/api/zorec/agent", json=body, headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status_code == 200, response.text
            result = response.json()
        else:
            failed, text, found = mcp(client, token, "ask_zorec", **body)
            assert not failed, text
            result = found["result"]
        (job,) = result["jobs"]
        assert job["state"] == "awaiting_approval"
        assert jobs(client)[job["id"]]["steps"][0]["action"] == "cluster.edit_node"


# -- request_id: asking again never prepares a second job ----------------------------


def test_the_same_request_id_returns_the_same_answer_and_no_second_job(client):
    token = access(client)
    model = Model(shutdown(client), Reply("Prepared.", "m"))
    client.use(model)
    ask = {"question": "Shut photos down", "prepare": True, "request_id": "paperclip-abc-0001"}
    before = set(jobs(client))
    first = mcp(client, token, "ask_zorec", **ask)[2]["result"]
    again = mcp(client, token, "ask_zorec", **ask)[2]["result"]
    assert again["replayed"] is True and "replayed" not in first
    assert again["jobs"] == first["jobs"] and again["text"] == first["text"]
    assert len(set(jobs(client)) - before) == 1
    assert len(model.chats) == 2  # one question: the model was not asked a second time


def test_a_request_id_belongs_to_one_question(client):
    token = access(client)
    client.use(Model(Reply("Fine.", "m")))
    ask = {"request_id": "paperclip-abc-0002"}
    assert not mcp(client, token, "ask_zorec", question="One?", **ask)[0]
    failed, text, _ = mcp(client, token, "ask_zorec", question="Another?", **ask)
    assert failed and "already belongs to a different question" in text


def test_a_cut_off_request_reports_its_jobs_and_does_not_ask_again(client):
    token = access(client)
    model = Model(shutdown(client), Reply("Prepared.", "m"))
    client.use(model)

    # The answer is lost after Zorec prepared the job: the stored result is gone.
    ask = {"question": "Shut photos down", "prepare": True, "request_id": "paperclip-abc-0003"}
    first = mcp(client, token, "ask_zorec", **ask)[2]["result"]
    (kept,) = client.rt.store.list(agents.ASKS)
    client.rt.store.put(agents.ASKS, kept["key"], {**kept, "result": None})
    before = set(jobs(client))
    again = mcp(client, token, "ask_zorec", **ask)[2]["result"]
    assert again["interrupted"] is True
    assert [j["id"] for j in again["jobs"]] == [j["id"] for j in first["jobs"]]
    assert set(jobs(client)) == before
    assert len(model.chats) == 2


def test_an_answer_is_kept_under_its_request_id(client):
    token = access(client)
    client.use(Model(Reply("Nothing to do.", "m")))
    ask = {"question": "Is it fine?", "request_id": "paperclip-abc-0004"}
    assert not mcp(client, token, "ask_zorec", **ask)[0]
    (kept,) = client.rt.store.list(agents.ASKS)
    assert kept["result"] is not None


CHANGED_NOTHING = "OpsTend changed nothing. This answer made neither a button nor a job."
UNSURE = "Whether a job was prepared is not certain: look under Jobs."


def test_a_program_that_only_asks_reads_that_nothing_changed(client):
    token = access(client)
    client.use(Model(Reply("The language is set to German.", "m")))
    result = mcp(client, token, "ask_zorec", question="Set the language to German")[2]["result"]
    assert result["text"] == f"The language is set to German.\n\n{CHANGED_NOTHING}"


def test_a_job_that_may_or_may_not_exist_is_said_to_be_unsure(client, monkeypatch):
    async def breaks(*_args):
        raise RuntimeError("the connection went")

    monkeypatch.setattr(agents, "_call", breaks)
    token = access(client)
    client.use(Model(shutdown(client), Reply("Done.", "m")))
    result = mcp(client, token, "ask_zorec", question="Shut photos down", prepare=True)[2]["result"]
    assert UNSURE in result["text"]
    assert "nothing has changed" not in result["text"]
