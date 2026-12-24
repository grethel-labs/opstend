"""Zorec with tool calling: it looks things up over OpsTend's MCP server, offers
changes as buttons, and falls back for models that cannot call tools. And the wire
format of tool calls for each kind of model server.
"""

import asyncio
import json
import re
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads.catalog import load_builtin
from opstend.zorec import assistant
from opstend.zorec.providers import (
    Anthropic,
    Ollama,
    OpenAICompatible,
    ProviderConfig,
    ProviderError,
    Reply,
    ToolCall,
    ToolSpec,
    ToolsUnsupported,
)


def config(**more):
    values = {
        "id": "lab",
        "label": "Lab",
        "kind": "openai",
        "url": "http://model/v1",
        "model": "m",
        "context_tokens": 64000,
    }
    return ProviderConfig(**{**values, **more})


class Model:
    """A scripted model: each step is a Reply, or a function of what it was sent."""

    def __init__(self, *script, cfg=None):
        self.config, self.script = cfg or config(), list(script)
        self.chats, self.completions = [], []

    @property
    def model(self):
        return self.config.model

    async def models(self):
        return [self.model]

    async def chat(self, system, messages, tools, max_tokens=None):
        self.chats.append({"system": system, "messages": list(messages), "tools": tools})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step(self.chats[-1]) if callable(step) else step

    async def complete(self, system, messages, max_tokens=None):
        self.completions.append(messages)
        return Reply("from the snapshot", self.model)


def asks(*calls):
    return Reply(
        "",
        "m",
        tool_calls=[
            ToolCall(f"c{n}", name, arguments) for n, (name, arguments) in enumerate(calls)
        ],
    )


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


def ask(client, question="How many systems are there?", mode="read"):
    response = client.post("/api/zorec", json={"question": question, "mode": mode})
    assert response.status_code == 200, response.text
    return response.json()


def last_results(chat):
    return [m for m in chat["messages"] if m["role"] == "tool"]


def test_zorec_looks_things_up_itself(client):
    def answer(chat):
        (result,) = last_results(chat)
        found = json.loads(result["content"])
        return Reply(f"There are {found['total']} systems.", "m")

    model = Model(asks(("list_systems", {"limit": 2})), answer)
    client.use(model)
    got = ask(client, "Tell me about my machines, in detail")
    assert got["text"] == "There are 5 systems." and got["used"] == ["Systems"]
    names = {t.name for t in model.chats[0]["tools"]}
    assert {"list_systems", "fleet_overview", "open_page", "show_diagram"} <= names
    assert "ask_zorec" not in names and not any(n.startswith("prepare_") for n in names)
    # The question travels without the fleet crammed into it.
    assert len(model.chats[0]["messages"][-1]["content"]) < 500 and not model.completions
    noted = [e for e in client.rt.audit.entries() if e["action"] == "ai.tool"]
    assert noted[0]["actor"] == "zorec:demo" and noted[0]["target"] == "tool/list_systems"


def test_a_change_is_only_a_button_and_pressing_it_prepares_the_persons_job(client):
    guest = next(g for g in client.get("/api/guests").json() if g["name"] == "photos")
    arguments = {"id": guest["id"], "action": "power", "params": {"action": "shutdown"}}
    model = Model(
        asks(("prepare_vm_or_container_action", {**arguments, "label": "Shut photos down"})),
        Reply("I added a button to shut photos down.", "m"),
    )
    client.use(model)
    before = {j["id"] for j in client.get("/api/jobs").json()}
    got = ask(client, "Please shut down photos for me", mode="edit")
    assert got["actions"] == [
        {
            "title": "Shut photos down",
            "action": "prepare_vm_or_container_action",
            "params": arguments,
            "tool": "prepare_vm_or_container_action",
            "preview": "",  # this tool has no check before it is offered
        }
    ]
    assert {j["id"] for j in client.get("/api/jobs").json()} == before  # nothing yet
    assert "Nothing has happened yet" in last_results(model.chats[1])[0]["content"]
    job = client.post(
        "/api/zorec/prepare",
        json={"tool": got["actions"][0]["tool"], "arguments": got["actions"][0]["params"]},
    ).json()
    assert job["state"] == "awaiting_approval" and job["requested_by"] == "demo"


def test_read_mode_offers_no_change_and_a_forced_call_gets_nowhere(client):
    model = Model(asks(("prepare_update_rollout", {})), Reply("No.", "m"))
    client.use(model)
    got = ask(client, "Update everything please, just do it")
    assert got["actions"] == []
    assert not any(t.name.startswith("prepare_") for t in model.chats[0]["tools"])
    (result,) = last_results(model.chats[1])
    assert result["is_error"] and "no tool" in result["content"]


def test_directory_repair_is_offered_to_an_admin_and_requires_approval(client):
    group = {"group": "tabletop"}
    model = Model(
        asks(("check_directory_group", group)),
        asks(("prepare_directory_group", group)),
        Reply("Create the missing FreeIPA group.", "m"),
    )
    client.use(model)
    got = ask(client, "Find the missing tabletop group and create it", mode="edit")
    (result,) = last_results(model.chats[1])
    assert json.loads(result["content"]) == {"group": "tabletop", "exists": False}
    (offer,) = got["actions"]
    job = client.post(
        "/api/zorec/prepare", json={"tool": offer["tool"], "arguments": offer["params"]}
    ).json()
    assert job["state"] == "awaiting_approval"
    assert not client.get("/api/directory/groups/tabletop").json()["exists"]
    approved = client.post(
        f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
    )
    assert approved.status_code == 200, approved.text
    for _ in range(100):
        if client.get(f"/api/jobs/{job['id']}").json()["job"]["state"] == "succeeded":
            break
        asyncio.run(asyncio.sleep(0.02))
    assert client.get("/api/directory/groups/tabletop").json()["exists"]


def test_zorec_egress_repair_keeps_existing_policy_until_approval(client):
    app = next(w for w in client.get("/api/workloads").json() if w["state"] == "running")
    id_ = app["id"]
    app["network"] = {"egress": "allowlist", "egress_hosts": ["updates.example.org"], "lan": False}
    stored = client.rt.store.get("workload", id_)
    client.rt.store.put("workload", id_, {**stored, "network": app["network"]})
    args = {"id": id_, "hosts": ["auth.example.org"]}
    model = Model(
        asks(("inspect_application_access", {"id": id_})),
        asks(("prepare_application_egress", args)),
        Reply("Allow the sign-in host.", "m"),
    )
    client.use(model)
    got = ask(client, f"Allow auth.example.org for {id_}", mode="edit")
    (offer,) = got["actions"]
    current = client.get(f"/api/workloads/{id_}/egress-probe?host=auth.example.org")
    assert current.json()["state"] == "blocked_by_policy"
    job = client.post(
        "/api/zorec/prepare", json={"tool": offer["tool"], "arguments": offer["params"]}
    ).json()
    assert job["state"] == "awaiting_approval"
    (step,) = job["steps"]
    assert step["params"]["network"]["egress_hosts"] == ["auth.example.org", "updates.example.org"]
    assert client.rt.store.get("workload", id_)["network"] == app["network"]


def test_wrong_arguments_come_back_to_the_model(client):
    broken = Reply("", "m", tool_calls=[ToolCall("c", "get_system", {}, "not valid JSON")])
    model = Model(broken, asks(("get_system", {"nope": 1})), Reply("Sorry.", "m"))
    client.use(model)
    ask(client, "Describe that one machine of mine")
    assert last_results(model.chats[1])[0]["content"] == "not valid JSON"
    assert "unknown argument" in last_results(model.chats[2])[-1]["content"]


def test_a_model_that_keeps_asking_is_told_to_answer(client):
    model = Model(*[asks(("fleet_overview", {})) for _ in range(assistant.ROUNDS + 1)])
    client.use(model)
    got = ask(client, "Look at everything again and again")
    assert len(model.chats) == assistant.ROUNDS + 1
    assert "call no more tools" in model.chats[-1]["messages"][-1]["content"]
    assert "narrower" in got["text"]


def test_models_without_tools_get_the_snapshot_and_are_not_asked_again(client):
    model = Model(ToolsUnsupported("cannot"))
    client.use(model)
    for _ in range(2):
        assert ask(client, "Give me your thoughts on the fleet")["text"] == "from the snapshot"
    assert len(model.chats) == 1 and len(model.completions) == 2
    assert "<fleet_data>" in model.completions[0][-1]["content"]
    small = Model(cfg=config(context_tokens=8192, model="small"))
    client.use(small)
    assert ask(client, "And what do you think?")["text"] == "from the snapshot"
    assert not small.chats


def test_the_rules_answer_at_once_only_what_needs_no_thought(client):
    model = Model(Reply("Looked.", "m"))
    client.use(model)
    opened = ask(client, "open network")
    assert opened["source"] == "rules" and opened["ui"][0]["target"] == "#/network"
    assert not model.chats
    # Before, "shut down" matched the rule for incidents and the model was never asked.
    assert ask(client, "Please shut down photos", mode="edit")["source"] == "model"


def test_only_changing_tools_can_be_pressed(client):
    for tool in ("fleet_overview", "ask_zorec", "approve", ""):
        got = client.post("/api/zorec/prepare", json={"tool": tool, "arguments": {}})
        assert got.status_code == 422, tool


# -- the wire formats ---------------------------------------------------------

SPEC = ToolSpec("list_systems", "All systems", {"type": "object", "properties": {}})


def run(provider, turns):
    return asyncio.run(provider.chat("system", turns, [SPEC]))


def conversation(reply):
    turns = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "", "reply": reply}]
    for call in reply.tool_calls:
        turns.append({"role": "tool", "call": call, "content": "{}", "is_error": False})
    return turns


def serve(answers, seen):
    def handle(request):
        seen.append(json.loads(request.content))
        status, body = answers.pop(0)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handle)


def test_openai_compatible_servers():
    call = {
        "id": "abc",
        "type": "function",
        "function": {"name": "list_systems", "arguments": '{"limit": 3}'},
        # Some servers need their own fields back, such as Gemini's thought signature.
        "extra_content": {"google": {"thought_signature": "sig"}},
    }
    asked = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}]}
    done = {"choices": [{"message": {"role": "assistant", "content": "five"}}]}
    seen: list = []
    provider = OpenAICompatible(config(), transport=serve([(200, asked), (200, done)], seen))
    first = run(provider, [{"role": "user", "content": "q"}])
    assert first.tool_calls == [ToolCall("abc", "list_systems", {"limit": 3})]
    assert seen[0]["tools"][0]["function"]["parameters"] == SPEC.schema
    assert run(provider, conversation(first)).text == "five"
    assistant_turn, result = seen[1]["messages"][2:]
    assert assistant_turn["tool_calls"] == [call]
    assert result == {"role": "tool", "tool_call_id": "abc", "content": "{}"}

    refusing = OpenAICompatible(
        config(),
        transport=serve([(400, {"error": {"message": "does not support tools"}})], []),
    )
    with pytest.raises(ToolsUnsupported):
        run(refusing, [{"role": "user", "content": "q"}])
    garbled = {
        "choices": [{"message": {"tool_calls": [{"function": {"name": "x", "arguments": "{not"}}]}}]
    }
    bad = OpenAICompatible(config(), transport=serve([(200, garbled)], []))
    (broken,) = run(bad, [{"role": "user", "content": "q"}]).tool_calls
    assert "not valid JSON" in broken.broken and broken.id == "call_0"


def test_ollama():
    message = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"function": {"name": "list_systems", "arguments": {"limit": 1}}}],
    }
    done = {"message": {"role": "assistant", "content": "one"}}
    seen: list = []
    provider = Ollama(
        config(kind="ollama", url="http://ollama"),
        transport=serve([(200, {"message": message}), (200, done)], seen),
    )
    first = run(provider, [{"role": "user", "content": "q"}])
    assert first.tool_calls == [ToolCall("call_0", "list_systems", {"limit": 1})]
    assert run(provider, conversation(first)).text == "one"
    assert seen[1]["messages"][2] == message
    assert seen[1]["messages"][3] == {"role": "tool", "tool_name": "list_systems", "content": "{}"}


def test_claude():
    blocks = [
        SimpleNamespace(type="thinking", thinking="…", signature="s"),
        SimpleNamespace(type="tool_use", id="t1", name="list_systems", input={"limit": 1}),
        SimpleNamespace(type="tool_use", id="t2", name="list_systems", input={}),
    ]
    seen: list = []

    async def create(**request):
        seen.append(request)
        content = blocks if len(seen) == 1 else [SimpleNamespace(type="text", text="done")]
        return SimpleNamespace(
            content=content,
            model="claude",
            stop_reason="tool_use" if len(seen) == 1 else "end_turn",
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    provider = Anthropic.__new__(Anthropic)
    provider.config = config(kind="anthropic", model="claude-opus-5-5")
    provider._anthropic = SimpleNamespace(
        RateLimitError=KeyError,
        AuthenticationError=KeyError,
        APIStatusError=KeyError,
        APIConnectionError=KeyError,
    )
    provider.client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    first = run(provider, [{"role": "user", "content": "q"}])
    assert [c.id for c in first.tool_calls] == ["t1", "t2"]
    assert seen[0]["tools"] == [
        {"name": "list_systems", "description": "All systems", "input_schema": SPEC.schema}
    ]
    assert run(provider, conversation(first)).text == "done"
    wire = seen[1]["messages"]
    assert wire[1] == {"role": "assistant", "content": blocks}  # unchanged, thinking too
    assert [r["tool_use_id"] for r in wire[2]["content"]] == ["t1", "t2"] and len(wire) == 3


def test_a_model_that_is_not_there_is_said_so_not_a_server_error(client):
    model = Model(asks(("fleet_overview", {})), ProviderError("the model did not answer in time"))
    client.use(model)
    got = ask(client, "What do you make of the fleet right now?")
    assert got["source"] == "rules"  # the rules know something; otherwise "offline"
    model.script = [ProviderError("gone")]
    got = ask(client, "Sing me a song")
    assert got["state"] == "offline" and "gone" in got["text"]


def test_zorec_guides_host_management_in_the_admin_app(client):
    address = "192.0.2.41"
    node_id = "node-pi-sensor"
    model = Model(
        asks(("guide_add_host", {"address": address, "user": "lab", "name": "new-node"})),
        Reply("Confirm the SSH fingerprint, then sign in using the form.", "m"),
        asks(("guide_edit_or_remove_host", {"node": node_id, "operation": "remove"})),
        Reply("Read the removal preview.", "m"),
    )
    client.use(model)
    before = len(client.get("/api/jobs").json())
    (add,) = ask(client, f"Help me add a new host at {address}")["ui"]
    assert add["target"] == f"#/infra/add?address={address}&user=lab&name=new-node&where=lan"
    (remove,) = ask(client, "Help me remove the sensor node")["ui"]
    assert remove["target"] == f"#/cluster?node={node_id}&operation=remove"
    assert len(client.get("/api/jobs").json()) == before


def test_zorec_guides_application_installation_and_management(client):
    model = Model(
        asks(("guide_install_application", {"adapter": "paperless"})),
        Reply("Review the installation form.", "m"),
        asks(("guide_install_application", {"repository": "https://github.com/acme/docs"})),
        Reply("Review the repository in the builder.", "m"),
        asks(("guide_manage_application", {"id": "kuma", "section": "backups"})),
        Reply("Review the existing backups.", "m"),
    )
    client.use(model)
    before = len(client.get("/api/jobs").json())
    (catalog,) = ask(client, "Help me install Paperless")["ui"]
    assert catalog["target"] == "#/apps/install/paperless"
    (source,) = ask(client, "Help me install https://github.com/acme/docs")["ui"]
    assert source["target"] == "#/apps/new?repo=https%3A%2F%2Fgithub.com%2Facme%2Fdocs"
    navigate, highlight = ask(client, "Help me restore Uptime Kuma")["ui"]
    assert navigate["target"] == "#/apps/kuma"
    assert highlight["target"] == "apps/kuma/backups"
    assert len(client.get("/api/jobs").json()) == before


def test_zorec_rejects_application_links_with_secrets_or_url_overrides(client):
    client.use(
        Model(
            asks(
                (
                    "guide_install_application",
                    {"repository": "https://github.com/acme/repo?token=bogus"},
                )
            ),
            Reply("Use the plain public repository URL.", "m"),
        )
    )
    assert ask(client, "Guide me through this software setup")["ui"] == []


def test_zorec_guides_to_protected_identity_import(client):
    client.use(
        Model(
            asks(("guide_identity_provider", {})),
            Reply("Fill in identity settings from the identity plan in the form.", "m"),
        )
    )
    navigate, highlight = ask(client, "Connect our central identity provider")["ui"]
    assert navigate["target"] == "#/settings?tab=users"
    assert highlight["target"] == "users/identity/import"


def test_zorec_prefills_only_workload_specific_setting_keys(client):
    client.use(
        Model(
            asks(
                (
                    "guide_application_settings",
                    {"id": "mqtt-broker", "settings": {"username": "desk-sensor"}},
                )
            ),
            Reply("Review the filled value and apply the change.", "m"),
        )
    )
    open_page, fill = ask(client, "Use desk-sensor as the MQTT username")["ui"]
    assert open_page["target"] == "#/apps/mqtt-broker"
    assert fill["target"] == "app/settings/username"
    assert fill["value"] == "desk-sensor"


def test_every_catalog_setting_can_be_offered_in_the_application_form():
    """The guidance names a setting by the id the form gives it (page_targets.json); a name
    it could not send would leave that application's setting out."""
    for adapter in load_builtin().values():
        for setting in adapter.settings:
            assert re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", setting.name), (adapter.id, setting.name)
