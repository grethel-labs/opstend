"""Paths of a published name that are blocked or open only after sign-in, and what an
adapter wants closed (`opstend.entry.paths`).
"""

import json
import re

import pytest
from pydantic import ValidationError

from opstend import runtime
from opstend.core.models import Publication
from opstend.entry import caddy, guard, paths, service
from opstend.entry.endpoint import PathRule, SignIn
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.models import Workload
from test_entry_api import KUMA, STATUS, client, finish, names  # noqa: F401
from test_entry_guard import guard_of, identity_data, signed_world
from test_entry_service import HOME, World, app, entry

CATALOG = load_builtin()
ADMIN = PathRule(path="/admin")
VAULT = "pub-vault-example-org"


def rule(path: str, mode: str = "blocked") -> PathRule:
    return PathRule(path=path, mode=mode)


def vault_world() -> World:
    world = World(entry(), app("media", HOME))
    w = CATALOG["vaultwarden"].instantiate("vault", "Vault", {}, {"admin_token": "vault-token"})
    w.host_id, w.state = HOME, "running"
    world.store.put("workload", "vault", w.model_dump(mode="json"))
    return world


# --- what a path is ---------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/admin", "/admin/", " /admin "])
def test_a_path_is_kept_in_one_form(path):
    assert PathRule(path=path).path == "/admin"


@pytest.mark.parametrize(
    "path",
    ["/", "", "admin", "/a//b", "/a/../b", "/./a", "/a b", "/a%2Fb", "/a?x=1", "/a*", "/{x}"],
)
def test_anything_else_is_refused(path):
    with pytest.raises(ValidationError, match="is not a path"):
        PathRule(path=path)


def test_the_expression_holds_for_the_path_and_all_below_it_and_nothing_beside_it():
    found = re.compile(paths.pattern("/admin"))
    for same in ("/admin", "/admin/", "/ADMIN", "//admin", "/./admin", "/admin/users/1",
                 "/admin;x=1", "/admin%2Fusers", "\\admin", "/admin\\users", "/admin "):  # fmt: skip
        assert found.search(same), same
    for other in ("/", "/administrator", "/admin-tools", "/admin.css", "/api/admin", "/adm"):
        assert not found.search(other), other
    deeper = re.compile(paths.pattern("/api/v1.0"))
    assert deeper.search("/api//v1.0/x") and deeper.search("/api/./v1.0")
    assert not deeper.search("/api/v100")


def closed(rule: str, path: str) -> bool:
    """Whether a decoded path, as it was sent, falls under the rule (what Caddy's matchers
    say together; the cleaned path is Caddy's own part)."""
    if re.search(paths.pattern(rule), path):
        return True
    return bool(re.search(paths.loose(rule), path) and re.search(paths.UPWARDS, path))


def test_path_parameters_and_backslashes_count_as_an_application_may_read_them():
    for path in ("/x/..;/admin", "/;x/admin", "/;/admin", "/x\\..\\admin", "/.;/admin",
                 "/x/y/..;a/..;b/Admin/users", "/x\n/..;/admin", "\\;x\\admin"):  # fmt: skip
        assert closed("/admin", path), path
    for path in ("/a;x/b", "/a/x/..;/b", "/a/b;y", "/a;x/;y/b/c", "/x/..;/a/b"):
        assert closed("/a/b", path), path
    for path in ("/api;v=1/users", "/files/admin-list;x", "/x;y/administrator", "/api;v=1/admin",
                 "/x/..;/administrator", "/x/..admin", "/x..;/admin"):  # fmt: skip
        assert not closed("/admin", path), path
    for path in ("/a;x/c", "/a/c/b", "/b/..;/a", "/x;y/a/b"):
        assert not closed("/a/b", path), path


# --- the entry --------------------------------------------------------------------------


async def test_a_blocked_path_is_refused_before_anything_is_forwarded():
    world = World(entry(), app("media", HOME))
    await world.publish(path_rules=[ADMIN, rule("/open", "open")])
    first, last = guard_of(world, "media.example.org")
    assert first["terminal"] and first["handle"][0]["status_code"] == 403
    said = {"pattern": paths.pattern("/admin")}
    # Compared as it was sent and once cleaned.
    assert first["match"] == [
        {"path_regexp": said},
        {"vars_regexp": {"{http.request.uri.path}": said}},
        # Sent with "..": both expressions must hold.
        {
            "vars_regexp": {"{http.request.uri.path}": {"pattern": paths.loose("/admin")}},
            "not": [
                {"not": [{"vars_regexp": {"{http.request.uri.path}": {"pattern": paths.UPWARDS}}}]}
            ],
        },
    ]
    assert last["handle"][-1]["handler"] == "reverse_proxy" and "match" not in last
    assert "/open" not in json.dumps(world.desired().configs["entry"])


async def test_a_path_with_sign_in_asks_there_and_nowhere_else():
    world, provider = signed_world()
    await world.publish(path_rules=[rule("/admin", "sign_in")], path_groups=["ops"])
    assert provider.guards == {"media.example.org": ["ops"]}, "asked before the name opens"
    assert guard.wanted(world.store, CATALOG) == {"media.example.org": ["ops"]}
    strip, prefix, asks, rest = guard_of(world, "media.example.org")
    # A client cannot name itself to the application on the open paths either.
    assert "X-Authentik-Username" in strip["handle"][0]["request"]["delete"]
    assert prefix["match"] == [{"path": ["/outpost.goauthentik.io/*"]}]
    assert asks["terminal"] and asks["match"][0] == {
        "path_regexp": {"pattern": paths.pattern("/admin")}
    }
    assert asks["handle"][-1]["routes"][0]["handle"][0]["upstreams"] == [
        {"dial": "192.168.1.21:9000"}
    ]
    assert "match" not in rest and rest["handle"][-1]["handler"] == "reverse_proxy"
    # Removing the entry takes the guard with it.
    await service.run(world.ctx, "publication.remove", {"publication": "pub-media-example-org"})
    assert provider.guards == {}


async def test_without_a_sign_in_service_a_path_with_sign_in_stays_closed():
    world = World(entry(), app("media", HOME))
    rules = [rule("/admin", "sign_in")]
    with pytest.raises(service.EntryError, match="Users and sign-in"):
        await world.publish(path_rules=rules)
    # Stored while there was one, which is gone now.
    doc = world.new(path_rules=rules)["document"]
    world.store.put("publication", doc["id"], {**doc, "state": "live"})
    steps = guard_of(world, "media.example.org")
    asks, rest = steps[-2:]
    assert asks["handle"][0]["status_code"] == 503 and asks["match"] and asks["terminal"]
    assert rest["handle"][-1]["handler"] == "reverse_proxy"


async def test_without_a_reachable_sign_in_service_no_client_names_itself():
    """The rest of the name still reaches the application, which may trust those headers."""
    world, _ = signed_world()
    await world.publish(path_rules=[rule("/admin", "sign_in")])
    identity = world.store.get("workload", "sign-in")
    world.store.put("workload", "sign-in", {**identity, "closed_off": {"server": {}}})
    strip, asks, rest = guard_of(world, "media.example.org")
    assert strip == {"handle": [{"handler": "headers", "request": {
        "delete": ["X-Authentik-Username", "X-Authentik-Groups"]}}]}  # fmt: skip
    assert asks["handle"][0]["status_code"] == 503 and "match" not in rest
    # Removed altogether: the headers its adapter names are still known.
    world.store.put("workload", "sign-in", {**identity, "state": "removed"})
    known = {**CATALOG, "sign-in": Adapter.model_validate(identity_data())}
    routes = service.desired(world.store, known).configs["entry"]["apps"]["http"]["servers"]
    steps = routes["entry"]["routes"][0]["handle"][0]["routes"]
    assert set(steps[0]["handle"][0]["request"]["delete"]) == {
        "X-Authentik-Username", "X-Authentik-Groups"}  # fmt: skip
    assert steps[1]["handle"][0]["status_code"] == 503


def test_a_route_without_any_guard_closes_its_paths_with_sign_in():
    route = caddy.Route("a.example.org", "192.168.1.2:80", sign_in_paths=("/admin",))
    steps = caddy.config([route])["apps"]["http"]["servers"]["entry"]["routes"][0]["handle"][0]
    assert steps["routes"][0]["handle"][0]["status_code"] == 403


async def test_a_name_with_sign_in_blocks_paths_but_has_no_second_sign_in():
    world, _ = signed_world()
    required = SignIn(mode="required", groups=["family"])
    with pytest.raises(service.EntryError, match="as a whole"):
        await world.publish(sign_in=required, path_rules=[rule("/admin", "sign_in")])
    await world.publish(sign_in=required, path_rules=[ADMIN])
    first = guard_of(world, "media.example.org")[0]
    assert first["handle"][0]["status_code"] == 403, "before anyone is asked to sign in"
    # Nor later: the groups of the path would give way to those of the name.
    p = {"publication": "pub-media-example-org"}
    await service.run(world.ctx, "publication.sign_in", {**p, "sign_in": {"mode": "none"}})
    rules = [{"path": "/admin", "mode": "sign_in"}]
    await service.run(world.ctx, "publication.paths", {**p, "paths": rules, "path_groups": ["ops"]})
    with pytest.raises(service.EntryError, match="as a whole"):
        await service.run(
            world.ctx, "publication.sign_in", {**p, "sign_in": required.model_dump(mode="json")}
        )


async def test_changing_the_paths_and_the_way_back():
    world, provider = signed_world()
    await world.publish()
    p = {"publication": "pub-media-example-org", "path_groups": ["ops"],
         "paths": [{"path": "/admin", "mode": "sign_in"}]}  # fmt: skip
    result = await service.run(world.ctx, "publication.paths", p)
    assert world.stored()["paths"] == p["paths"] and provider.guards
    assert await service.verify(world.ctx, "publication.paths", p, result)
    await service.undo(world.ctx, "publication.paths", p, result)
    assert world.stored()["paths"] == [] and provider.guards == {}
    assert len(guard_of(world, "media.example.org")) == 1


async def test_a_reverse_proxy_of_your_own_is_told_which_paths_to_refuse():
    world = World(app("media", HOME))
    world.store.set_meta(service.PROVIDER, "external")
    await world.publish(path_rules=[ADMIN, rule("/x", "open")])
    [route] = service.external_routes(world.store, CATALOG)
    assert route["blocked_paths"] == ["/admin"]
    asked = Publication.model_validate(
        {**world.stored(), "paths": [{"path": "/admin", "mode": "sign_in"}]}
    )
    assert "Only the entry OpsTend runs" in service.sign_in_problem(world.store, CATALOG, asked)


# --- what the adapter wants closed --------------------------------------------------------


def test_an_adapter_names_a_path_of_a_port_it_has():
    data = CATALOG["vaultwarden"].model_dump(mode="json")
    closed = data["closed_paths"][0]
    assert closed["path"] == "/admin"
    for wrong, why in (({"port": 81}, "no TCP port 81"), ({"path": "admin"}, "is not a path")):
        with pytest.raises(ValidationError, match=why):
            Adapter.model_validate({**data, "closed_paths": [{**closed, **wrong}]})
    with pytest.raises(ValidationError, match="named twice"):
        Adapter.model_validate({**data, "closed_paths": [closed, {**closed, "path": "/Admin"}]})
    # Not in what an application keeps, and not written where it is unused: nodes of an
    # earlier version read both strictly.
    assert "closed_paths" not in CATALOG["vaultwarden"].definition()
    assert "closed_paths" not in CATALOG["whoami"].model_dump(mode="json")


def test_what_nobody_chose_is_blocked():
    closed = CATALOG["vaultwarden"].closed_paths
    assert paths.completed([], closed) == [ADMIN]
    assert paths.completed([rule("/Admin", "open")], closed) == [rule("/Admin", "open")]
    assert paths.completed([rule("/x")], closed) == [ADMIN, rule("/x")]


async def test_a_name_published_before_stays_as_it_is_and_says_what_is_undecided():
    world = vault_world()
    w = Workload.model_validate(world.store.get("workload", "vault"))
    doc = service.document(
        world.store, w, service="app", port=80, hostname="vault.example.org", access=[],
        certificate="internal", max_upload_mb=1024, user="anna",
    )  # fmt: skip
    for key in ("paths", "path_groups"):  # as an earlier version stored it
        doc.pop(key)
    world.store.put("publication", VAULT, {**doc, "state": "live"})
    assert len(guard_of(world, "vault.example.org")) == 1, "served as before"
    pub = Publication.model_validate(world.store.get("publication", VAULT))
    row = service.shown(world.store, pub, {}, CATALOG)
    assert row["undecided_paths"] == [{"path": "/admin", "label": "Admin page"}]
    open_ = {"publication": VAULT, "paths": [{"path": "/admin", "mode": "open"}]}
    await service.run(world.ctx, "publication.paths", open_)
    pub = Publication.model_validate(world.store.get("publication", VAULT))
    assert service.shown(world.store, pub, {}, CATALOG)["undecided_paths"] == []


async def test_an_application_that_publishes_itself_closes_them_too():
    world = vault_world()
    doc = world.store.get("workload", "vault")
    doc["services"][0]["ports"][0].update(exposure="public", hostname="vault.example.org")
    w = Workload.model_validate(doc)
    world.store.put("node", "b", {"id": "b", "name": "node-b", "state": "healthy", "features": []})
    steps, notes = await service.steps_for(world.ctx, w, "anna")
    assert steps == [] and "node-b" in notes[0], "a node that would leave the block out"
    world.store.put("node", "b", {"id": "b", "name": "node-b", "state": "healthy",
                                  "features": [paths.FEATURE]})  # fmt: skip
    [step], _ = await service.steps_for(world.ctx, w, "anna")
    assert step["document"]["paths"] == [{"path": "/admin", "mode": "blocked"}]


# --- a fleet with a node of an earlier version -------------------------------------------


def test_no_rule_is_stored_while_a_node_would_leave_it_out():
    from opstend.workloads import holdback
    from test_adapter_setting_keys import STORED, rt

    assert paths.FEATURE in runtime.FEATURES
    put = {"op": "put", "kind": "publication", "id": "p", "data": {"paths": [{"path": "/admin"}]}}
    with pytest.raises(holdback.HeldBack, match="node-b"):
        holdback.hold_back(rt(), put)
    holdback.hold_back(rt(paths.FEATURE), put)
    holdback.hold_back(rt(), {**put, "data": {"paths": []}})
    # What has rules already goes on being written: its status, its withdrawal.
    STORED[("publication", "p")] = put["data"]
    try:
        holdback.hold_back(rt(), put)
    finally:
        STORED.clear()
    adapter = {"op": "put", "kind": "adapter", "id": "v", "data": {"closed_paths": [{}]}}
    with pytest.raises(holdback.HeldBack, match="closes paths"):
        holdback.hold_back(rt(), adapter)


# --- the API ------------------------------------------------------------------------------


def test_publishing_vaultwarden_blocks_its_admin_page_unless_chosen(client):  # noqa: F811
    doc = vault_world().store.get("workload", "vault")
    doc.update(id="passwords", host_id="linux:nuc-c")
    client.rt.store.put("workload", "passwords", doc)
    asked = {"workload": "passwords", "service": "app", "port": 80,
             "hostname": "vault.workshop.example"}  # fmt: skip
    ports = client.get(f"/api/workloads/{doc['id']}/publications").json()["ports"]
    assert ports[0]["closed_paths"] == [{"path": "/admin", "label": "Admin page"}]
    r = client.post("/api/publications", json=asked)
    assert r.status_code == 200, r.text
    assert r.json()["steps"][0]["effect"].endswith("Paths: /admin blocked")
    finish(client, r)
    row = names(client)["vault.workshop.example"]
    assert row["paths"] == [{"path": "/admin", "mode": "blocked"}] and not row["undecided_paths"]
    # Opened knowingly, with before and after in the preview.
    url = f"/api/publications/{row['id']}/paths"
    assert client.put(url, json={"paths": []}).status_code == 409, "still the same rules"
    r = client.put(url, json={"paths": [{"path": "/admin", "mode": "open"}]})
    assert r.json()["steps"][0]["effect"] == (
        "Change the paths of vault.workshop.example: before /admin blocked; after /admin open"
    )
    finish(client, r)
    assert names(client)["vault.workshop.example"]["paths"][0]["mode"] == "open"
    chosen = {**asked, "hostname": "v2.workshop.example",
              "paths": [{"path": "/admin", "mode": "open"}]}  # fmt: skip
    r = client.post("/api/publications", json=chosen)
    assert r.json()["steps"][0]["effect"].endswith("Paths: /admin open")


def test_the_paths_of_any_web_entry_are_a_job(client):  # noqa: F811
    url = f"/api/publications/{STATUS}/paths"
    # Groups count only where a path asks for sign-in.
    unused = {"paths": [{"path": "/a"}], "path_groups": ["ops"]}
    assert client.put(url, json=unused).json()["steps"][0]["params"]["path_groups"] == []
    for body, why in (
        ({"paths": [{"path": "admin"}]}, "is not a path"),
        ({"paths": [{"path": "/a"}, {"path": "/A/"}]}, "named twice"),
        ({"paths": [{"path": "/a", "mode": "sign_in"}]}, "Users and sign-in"),
        ({"paths": [{"path": "/a", "mode": "sign_in"}], "path_groups": ["Ops Team"]}, "lowercase"),
    ):
        r = client.put(url, json=body)
        assert r.status_code == 422 and why in r.text, r.text
    from test_entry_api import with_identity

    with_identity(client)
    body = {"paths": [{"path": "/a", "mode": "sign_in"}], "path_groups": ["ops"]}
    finish(client, client.put(url, json=body))
    assert guard.seen(client.rt.store)["guards"] == {"status.workshop.example": ["ops"]}
    assert client.put("/api/publications/none/paths", json={"paths": []}).status_code == 404
    tcp = {**KUMA, "protocol": "tcp", "public_port": 3001, "open_to_everyone": True,
           "paths": [{"path": "/a"}]}  # fmt: skip
    r = client.post("/api/publications", json=tcp)
    assert r.status_code == 422 and "no paths" in r.text
