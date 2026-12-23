"""`GET /api/web-apps`: every hosted service with a web interface of its own, with the
address to open it, and nothing that could not be shown on a start page.
"""

import json
import re
from types import SimpleNamespace

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from opstend import directory, runtime, web_apps
from opstend.ai_tools import a2a
from opstend.api.app import build_app
from opstend.api.auth import hash_password
from opstend.config import Config
from opstend.core.models import Node, NodeState, Publication, PublicationState
from opstend.runtime import Runtime
from opstend.workloads import catalog, holdback, pending
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Environment, WorkloadState
from test_users import ADMIN_PW, PW, add, signed_in

FIELDS = {
    "id",
    "name",
    "kind",
    "state",
    "url",
    "local_url",
    "sign_in",
    "site",
    "host_name",
    "host_down",
}
STATUS = "pub-status-workshop-example"


@pytest.fixture
def rt():
    return Runtime(Config(), demo=True, demo_delay=0.0)


@pytest.fixture
def client(rt):
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        yield c


def listed(c) -> dict[str, dict]:
    response = c.get("/api/web-apps")
    assert response.status_code == 200, response.text
    return {a["id"]: a for a in response.json()}


def install(rt, adapter: str, ident: str, **change):
    """An application of a catalog adapter, running on the demo's host-b."""
    found = load_builtin()[adapter]
    secrets = {x.name: f"sec-{x.name}" for x in found.settings if x.type == "secret"}
    values = {x.name: "x" for x in found.settings if x.required and x.type == "string"}
    w = found.instantiate(ident, ident.title(), values, secrets)
    w.host_id, w.state = "linux:host-b", WorkloadState.RUNNING
    w = w.model_copy(update=change)
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    return w


def publish(rt, ident: str, workload: str, service: str, port: int, **change):
    doc = rt.store.get("publication", STATUS)
    pub = Publication.model_validate(doc).model_copy(
        update={
            "id": f"pub-{ident}",
            "hostname": f"{ident}.workshop.example",
            "service_id": f"wl-{workload}",
        }
    )
    data = pub.model_dump(mode="json")
    data["endpoint"] = {"kind": "workload", "workload": workload, "service": service, "port": port}
    data["workload_id"] = None
    data.update(change)
    rt.store.put(
        "publication", data["id"], Publication.model_validate(data).model_dump(mode="json")
    )


def address(rt) -> str:
    return rt.store.get("host", "linux:host-b")["address"]


def test_the_demo_lists_its_services_with_a_published_address_and_a_local_one(client):
    found = listed(client)
    assert {"kuma", "push"} <= set(found)
    kuma = found["kuma"]
    assert kuma["url"] == "https://status.workshop.example"
    assert re.fullmatch(r"http://[\d.]+:3001", kuma["local_url"])
    assert kuma["state"] == "running" and kuma["kind"] == "application"
    assert kuma["host_name"] and kuma["site"] and kuma["sign_in"] is False


def test_a_published_name_alone_is_enough_and_has_no_local_address_for_an_inside_port(rt, client):
    doc = rt.store.get("workload", "push")
    for service in doc["services"]:
        for port in service["ports"]:
            port["exposure"] = "internal"
    rt.store.put("workload", "push", doc)
    push = listed(client)["push"]
    assert push["url"] == "https://push.workshop.example" and push["local_url"] is None


def test_an_application_reachable_in_the_local_network_only(rt, client):
    install(rt, "jellyfin", "films")
    films = listed(client)["films"]
    assert films["name"] == "Films" and films["url"] is None
    assert films["local_url"] == f"http://{address(rt)}:8096"


def test_a_moved_host_port_and_a_fixed_address_are_the_ones_to_open(rt, client):
    install(rt, "jellyfin", "films", host_ports={"8096/tcp": 20001})
    install(rt, "gitea", "code", address="192.168.7.7/24")
    found = listed(client)
    assert found["films"]["local_url"] == f"http://{address(rt)}:20001"
    assert found["code"]["local_url"] == "http://192.168.7.7:3000", "the web port, never SSH"


def test_a_stopped_application_stays_in_the_list_and_says_so(rt, client):
    install(rt, "jellyfin", "films", state=WorkloadState.STOPPED)
    films = listed(client)["films"]
    assert films["state"] == "stopped" and films["local_url"]


def test_a_withdrawn_name_is_not_offered(rt, client):
    doc = rt.store.get("publication", STATUS)
    rt.store.put("publication", STATUS, {**doc, "state": PublicationState.WITHDRAWN})
    kuma = listed(client)["kuma"]
    assert kuma["url"] is None and kuma["local_url"]
    assert kuma["sign_in"] is False


def test_nothing_is_guessed_from_a_port(rt, client):
    install(rt, "mosquitto", "broker")
    install(rt, "advisories", "data2")
    assert not {"broker", "data2"} & set(listed(client))
    # A withdrawn name on such a port says nothing either; a live one does.
    publish(rt, "old", "data2", "server", 8444, state=PublicationState.WITHDRAWN)
    assert "data2" not in listed(client)
    publish(rt, "new", "data2", "server", 8444)
    assert listed(client)["data2"]["url"] == "https://new.workshop.example"


def test_a_name_on_another_port_is_not_taken_for_the_web_interface(rt, client):
    install(rt, "inference-gateway", "models")
    publish(rt, "api", "models", "gateway", 9447, sign_in={"mode": "none"})
    models = listed(client)["models"]
    assert models["url"] is None
    assert models["local_url"] == f"https://{address(rt)}:9445/ui/"
    publish(rt, "admin", "models", "gateway", 9445, sign_in={"mode": "required"})
    models = listed(client)["models"]
    assert models["url"] == "https://admin.workshop.example/ui/" and models["sign_in"] is True


def test_the_entry_itself_sandboxes_and_what_was_never_installed_are_left_out(rt, client):
    install(rt, "jellyfin", "trial", environment=Environment.SANDBOX)
    install(rt, "jellyfin", "plan", state=WorkloadState.DRAFT)
    install(rt, "jellyfin", "gone", state=WorkloadState.REMOVED)
    assert not {"entry", "trial", "plan", "gone", "kuma-sandbox"} & set(listed(client))


def test_an_application_that_fills_a_slot_is_a_system_service(rt, client):
    install(rt, "vaultwarden", "vault")
    assert listed(client)["vault"]["kind"] == "system-service"


def test_the_directory_opstend_runs_is_listed_with_its_own_page(rt, client, monkeypatch):
    node = rt.fleet().nodes()[0]
    target = {"hostname": "ipa.workshop.test", "realm": "WORKSHOP.TEST", "node": node.id}
    monkeypatch.setattr(directory, "managed", lambda rt: target)
    monkeypatch.setattr(directory, "selected", lambda rt: "directory")
    for state, told in (("connected", "running"), ("unavailable", "failed")):
        monkeypatch.setattr(directory, "observation", lambda rt, age, s=state: {"state": s})
        found = listed(client)["system:directory"]
        assert found["kind"] == "system-service" and found["state"] == told
        assert found["name"] == "FreeIPA" and found["host_name"] == node.name
        assert found["local_url"] == "https://ipa.workshop.test/ipa/ui/" and found["url"] is None
    monkeypatch.setattr(directory, "selected", lambda rt: "disabled")
    assert "system:directory" not in listed(client)


def test_a_host_whose_nodes_are_all_down_is_told(rt, client):
    node = rt.fleet().nodes()[0]
    install(rt, "jellyfin", "films", host_id=node.host_id)
    assert listed(client)["films"]["host_down"] is False
    for n in rt.fleet().nodes():
        if n.host_id == node.host_id:
            doc = rt.store.get("node", n.id)
            rt.store.put("node", n.id, {**doc, "state": NodeState.DOWN})
    assert listed(client)["films"]["host_down"] is True


def test_the_answer_holds_no_secret_and_no_internal_id(rt, client):
    w = install(rt, "vaultwarden", "vault")
    rt.store.put("workload", "vault", {**w.model_dump(mode="json"), "secrets": {"A": "sec-77"}})
    answer = client.get("/api/web-apps").json()
    assert answer and all(set(a) == FIELDS for a in answer)
    text = json.dumps(answer)
    assert "sec-77" not in text
    assert not re.search(r"(linux|proxmox|podman|node|host):[a-z0-9]", text), "no internal ids"
    assert answer == sorted(answer, key=lambda a: (a["name"].casefold(), a["id"]))


def test_every_declaration_in_the_catalog_is_a_port_it_offers():
    catalog = load_builtin()
    declared = {a.id: web_apps.declared(a) for a in catalog.values()}
    assert {k for k, v in declared.items() if v} == {
        "gitea",
        "home-assistant",
        "inference-gateway",
        "inference-gateway-remote",
        "inference-gateway-vulkan",
        "jellyfin",
        "paperless",
        "repo-guard",
        "uptime-kuma",
        "vaultwarden",
        "whoami",
    }
    for ident, web in declared.items():
        if web is None:
            continue
        service = next(s for s in catalog[ident].services if s.name == web.service)
        port = next(p for p in service.ports if p.container == web.port)
        assert port.exposure != "internal" and port.protocol == "tcp", ident


def test_an_adapter_of_ones_own_cannot_declare_a_port_it_does_not_offer():
    data = load_builtin()["jellyfin"].model_dump(mode="json")
    data["web"] = {"service": "server", "port": 1}
    with pytest.raises(ValueError, match="web"):
        type(load_builtin()["jellyfin"]).model_validate(data)


@pytest.fixture
def people(rt, monkeypatch):
    """An administrator and a viewer, checked like on a real system."""
    app = build_app(rt)
    with TestClient(app):
        admin = {"id": "boss", "name": "Boss", "role": "admin"}
        rt.store.put("user", "boss", {**admin, "password": hash_password(ADMIN_PW)})
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(rt, "fresh", lambda: False)
        monkeypatch.setattr(holdback, "old_nodes", lambda rt, feature, up_only=False: [])
        boss = signed_in(app, "boss", ADMIN_PW)
        add(boss, "vera", "viewer")
        yield {"boss": boss, "vera": signed_in(app, "vera", PW), "nobody": TestClient(app)}


def test_a_viewer_reads_it_and_nobody_without_signing_in(people):
    assert people["vera"].get("/api/web-apps").status_code == 200
    assert people["nobody"].get("/api/web-apps").status_code == 401


def test_a_token_may_be_limited_to_this_list(people, rt):
    boss, nobody = people["boss"], people["nobody"]
    made = boss.post(
        "/api/tokens", json={"name": "bookmarks", "role": "viewer", "only": "web-apps"}
    )
    assert made.status_code == 201, made.text
    bearer = {"authorization": f"Bearer {made.json()['token']}"}
    assert nobody.get("/api/web-apps", headers=bearer).status_code == 200
    for path in ("/api/publications", "/api/workloads", "/api/hosts", "/metrics"):
        assert nobody.get(path, headers=bearer).status_code == 403, path
    assert nobody.post("/api/tokens", headers=bearer, json={"name": "more"}).status_code == 403
    [token] = [t for t in boss.get("/api/tokens").json() if t["name"] == "bookmarks"]
    assert token["only"] == "web-apps"


def test_a_limited_token_only_reads_and_is_not_an_ai_access(people):
    for body in (
        {"name": "a", "role": "operator", "only": "web-apps"},
        {"name": "b", "role": "viewer", "only": "web-apps", "kind": "ai"},
    ):
        assert people["boss"].post("/api/tokens", json=body).status_code == 422, body


def test_a_limited_token_waits_until_every_node_knows_the_limit(people, rt, monkeypatch):
    monkeypatch.setattr(holdback, "old_nodes", lambda rt, feature, up_only=False: ["old-node"])
    body = {"name": "bookmarks", "role": "viewer", "only": "web-apps"}
    answer = people["boss"].post("/api/tokens", json=body)
    assert answer.status_code == 409 and "old-node" in answer.json()["detail"]


# --- a fleet where one node still runs an earlier version ---------------------------------


def fleet(*features):
    """A fleet whose other node knows everything of today but `web`, and what is named."""
    known = [f for f in runtime.FEATURES if f != catalog.WEB_FEATURE] + list(features)
    nodes = [Node(id="b", name="node-b", address="10.0.0.2", features=known)]
    return SimpleNamespace(
        demo=False,
        catalog=load_builtin(),
        store=SimpleNamespace(get=lambda kind, ident: None),
        fleet=lambda: SimpleNamespace(nodes=lambda: nodes),
    )


def put(kind: str, doc: dict) -> dict:
    return {"op": "put", "kind": kind, "id": doc["id"], "data": doc}


def stored(rt, command: dict) -> dict:
    """What `Runtime.write` would replicate."""
    command = holdback.trimmed(rt, command)
    holdback.hold_back(rt, command)
    return command["data"]


def test_an_application_never_keeps_the_web_interface_in_its_definition(rt, client):
    w = load_builtin()["gitea"].instantiate("films", "Films", {}, {})
    assert "web" not in w.definition, "else an earlier version would have to read it"
    # So installing it is not held back, and the list reads the catalog.
    stored(fleet(), put("workload", w.model_dump(mode="json")))


@pytest.mark.parametrize("kind", ["adapter", pending.KIND])
def test_a_copy_of_a_catalog_adapter_is_stored_without_web_while_a_node_is_old(kind):
    followed = load_builtin()["gitea"].model_dump(mode="json")
    command = put(kind, {**followed, "version": "9.9.9"})
    assert "web" not in stored(fleet(), command)
    assert command["data"]["web"], "the caller's document is left as it is"
    assert stored(fleet(catalog.WEB_FEATURE), command)["web"] == followed["web"]


@pytest.mark.parametrize("kind", ["adapter", pending.KIND])
def test_an_adapter_of_ones_own_with_web_waits_until_every_node_knows_it(kind):
    own = {**load_builtin()["gitea"].model_dump(mode="json"), "id": "my-films"}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        stored(fleet(), put(kind, own))
    assert stored(fleet(catalog.WEB_FEATURE), put(kind, own))["web"]
    stored(fleet(), put(kind, {**own, "web": None}))
    # A changed `web` under a catalog id would be lost by leaving it out: it waits too.
    changed = {**own, "id": "gitea", "web": {**own["web"], "path": "/other/"}}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        stored(fleet(), put(kind, changed))


def test_this_version_says_it_knows_web():
    assert catalog.WEB_FEATURE == "adapter-web"
    assert catalog.WEB_FEATURE in runtime.FEATURES
    assert web_apps.TOKEN_FEATURE in runtime.FEATURES


# --- the limited token on every way in ----------------------------------------------------


def limited(people) -> dict[str, str]:
    body = {"name": "bookmarks", "role": "viewer", "only": "web-apps"}
    return {
        "authorization": f"Bearer {people['boss'].post('/api/tokens', json=body).json()['token']}"
    }


def test_a_limited_token_opens_no_other_route(people):
    bearer, nobody = limited(people), people["nobody"]
    app = nobody.app
    tried, opened = 0, []
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        path = re.sub(r"\{[^}]+\}", "x", route.path)
        for method in route.methods:
            got = nobody.request(method, path, headers=bearer).status_code
            tried += 1
            if got in (401, 403) or (method, path) == ("GET", web_apps.PATH):
                continue
            # Only what answers anybody, signed in or not, may answer it.
            if nobody.request(method, path).status_code != got:
                opened.append(f"{method} {path} {got}")
    assert tried > 200 and not opened, opened
    for path in ("/api/stream", "/metrics", "/api/publications"):
        assert nobody.get(path, headers=bearer).status_code == 403, path


def test_a_limited_token_is_no_ai_access(people):
    bearer, nobody = limited(people), people["nobody"]
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    for path in ("/mcp", a2a.PATH):
        answer = nobody.post(path, json=call, headers=bearer)
        assert answer.status_code in (401, 403), (path, answer.status_code, answer.text)


@pytest.mark.parametrize(
    ("path", "refused"), [("/api/console?target=linux:host-b", 4401), ("/api/screen/x", 4403)]
)
def test_a_limited_token_opens_no_console_and_no_screen(people, path, refused):
    bearer, nobody = limited(people), people["nobody"]
    headers = {**bearer, "origin": "http://testserver"}
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        nobody.websocket_connect(path, headers=headers) as ws,
    ):
        ws.receive_text()
    assert closed.value.code == refused
