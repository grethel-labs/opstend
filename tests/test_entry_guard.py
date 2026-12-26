"""Sign-in in front of published names: the adapter field, the guard provider, and the
guards that follow the publications (contract C2).
"""

import json

import pytest
from pydantic import ValidationError

from opstend.core.store import Store
from opstend.entry import guard
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.models import WorkloadState

CATALOG = load_builtin()
FORWARD_AUTH = {
    "service": "server",
    "port": 9000,
    "path": "/outpost.goauthentik.io/auth/caddy",
    "prefix": "/outpost.goauthentik.io/",
    "copy_headers": ["X-Authentik-Username", "X-Authentik-Groups"],
}


def identity_data(**changes) -> dict:
    data = {
        "id": "sign-in",
        "name": "Sign-in",
        "version": "1.0.0",
        "description": "Checks who may pass.",
        "provides": ["identity"],
        "services": [
            {"name": "server", "image": "example.org/auth:1", "ports": [{"container": 9000,
                                                                       "exposure": "lan"}]},
            {"name": "glue", "image": "example.org/glue:1"},
        ],
        "forward_auth": FORWARD_AUTH,
        "actions": [
            {"id": "guard-add", "label": "Add", "service": "glue", "command": ["glue", "add"]},
            {"id": "guard-remove", "label": "Remove", "service": "glue",
             "command": ["glue", "remove"]},
            {"id": "guard-list", "label": "List", "service": "glue", "command": ["glue", "list"],
             "read": True},
        ],
    }  # fmt: skip
    data.update(changes)
    return data


def identity_app(store: Store, workload_id="sign-in", state=WorkloadState.RUNNING, host="linux:a"):
    adapter = Adapter.model_validate(identity_data())
    w = adapter.instantiate(workload_id, "Sign-in", {}, {})
    w.host_id, w.state = host, state
    store.put("workload", w.id, w.model_dump(mode="json"))
    return w


# --- the adapter field ------------------------------------------------------------------


def test_forward_auth_is_refused_without_the_identity_slot():
    with pytest.raises(ValidationError, match="only an adapter that provides identity"):
        Adapter.model_validate(identity_data(provides=[]))
    with pytest.raises(ValidationError, match="no service"):
        Adapter.model_validate(identity_data(forward_auth={**FORWARD_AUTH, "service": "nope"}))
    with pytest.raises(ValidationError, match="must offer port 9001"):
        Adapter.model_validate(identity_data(forward_auth={**FORWARD_AUTH, "port": 9001}))
    with pytest.raises(ValidationError, match="not a header"):
        Adapter.model_validate(
            identity_data(forward_auth={**FORWARD_AUTH, "copy_headers": ["Cookie"]})
        )
    adapter = Adapter.model_validate(identity_data())
    assert adapter.forward_auth is not None and adapter.forward_auth.port == 9000
    # Written as before when unused: a node of an earlier version reads adapters strictly.
    assert "forward_auth" not in CATALOG["whoami"].model_dump(mode="json")
    assert adapter.definition()["forward_auth"]["path"] == FORWARD_AUTH["path"]


# --- the provider -------------------------------------------------------------------------


def test_the_running_identity_application_is_the_guard_provider():
    store = Store()
    w = identity_app(store)
    found = guard.provider(store, CATALOG)
    assert found is not None and found.workload.id == w.id
    assert found.forward_auth.path == FORWARD_AUTH["path"] and guard.can_guard(found.adapter)
    # A second one is not asked: the oldest fills the slot.
    identity_app(store, "sign-in-2")
    assert guard.provider(store, CATALOG).workload.id == w.id


def test_no_provider_when_identity_is_not_running():
    store = Store()
    assert guard.provider(store, CATALOG) is None
    identity_app(store, state=WorkloadState.STOPPED)
    assert guard.provider(store, CATALOG) is None, "its actions cannot run now"
    # The entry keeps asking a stopped one (and gets no answer): names stay closed.
    assert guard.provider(store, CATALOG, running=False) is not None
    store.put("workload", "sign-in", {**store.get("workload", "sign-in"), "state": "removed"})
    assert guard.provider(store, CATALOG, running=False) is None


def test_arguments_of_the_guard_actions_are_checked():
    assert guard.arguments("guard-add", "app.example.org", ["ops", "family", "ops"]) == [
        "app.example.org",
        "family,ops",
    ]
    assert guard.arguments("guard-add", "app.example.org", []) == ["app.example.org", ""]
    assert guard.arguments("guard-remove", "app.example.org") == ["app.example.org"]
    for bad in ("--help", "app", "a b.example.org", "APP.example.org"):
        with pytest.raises(ValueError):
            guard.arguments("guard-remove", bad)
    with pytest.raises(ValueError):
        guard.arguments("guard-add", "app.example.org", ["Ops Team"])

    class Action:
        command = ["glue", "add"]

    assert guard.argv(Action(), ["x.example.org", ""]) == ["glue", "add", "--", "x.example.org", ""]
    Action.command = ["glue", "add", "--"]
    assert guard.argv(Action(), ["x.example.org"]) == ["glue", "add", "--", "x.example.org"]


# --- guards follow the publications -------------------------------------------------------

from opstend.entry import caddy, service  # noqa: E402
from opstend.entry.endpoint import SignIn  # noqa: E402
from test_entry_service import EDGE, HOME, World, app, entry  # noqa: E402


class Provider:
    """The identity service's guard actions, as OpsTend asks them."""

    def __init__(self, world: World, fail: str = ""):
        self.world = world
        self.fail = fail
        self.guards: dict[str, list[str]] = {}
        self.calls: list[tuple[str, list[str]]] = []

    async def __call__(self, action: str, args: list[str]):
        # Where in the entry's work it was asked: how many configurations were loaded.
        self.calls.append((action, args, len(self.world.hosts.did("reload"))))
        if action == self.fail:
            raise RuntimeError("authentik said no")
        if action == "guard-add":
            self.guards[args[0]] = [g for g in args[1].split(",") if g]
            return {"hostname": args[0], "groups": self.guards[args[0]]}
        if action == "guard-remove":
            return {"hostname": args[0], "removed": self.guards.pop(args[0], None) is not None}
        return [{"hostname": n, "groups": g} for n, g in self.guards.items()]


def signed_world(**kw) -> tuple[World, Provider]:
    world = World(entry(), app("media", HOME))
    identity_app(world.store, host=HOME)
    provider = Provider(world, **kw)
    world.ctx.ask = provider
    return world, provider


def guard_of(world: World, name: str):
    for r in world.desired().configs["entry"]["apps"]["http"]["servers"]["entry"]["routes"]:
        if r.get("match") == [{"host": [name]}]:
            return r["handle"][0]["routes"]
    raise AssertionError(name)


async def test_publishing_with_sign_in_adds_the_guard_first():
    world, provider = signed_world()
    sign_in = SignIn(mode="required", groups=["family"])
    await world.publish(sign_in=sign_in)
    assert provider.calls == [("guard-add", ["media.example.org", "family"], 0)], (
        "asked before the entry loaded anything"
    )
    assert world.hosts.did("reload"), "then the entry serves it"
    # The entry asks the identity service at its published port for every request.
    steps = guard_of(world, "media.example.org")
    check = steps[-1]["handle"][-1]["routes"][0]["handle"][0]
    assert check["upstreams"] == [{"dial": "192.168.1.21:9000"}]
    want = world.desired()
    assert service.Reach(network="opstend-wl-entry", address="192.168.1.21", port=9000) in (
        want.rules[EDGE].reach
    )


async def test_a_guard_the_provider_refuses_publishes_nothing():
    world, _provider = signed_world(fail="guard-add")
    with pytest.raises(service.EntryError, match="authentik said no"):
        await world.publish(sign_in=SignIn(mode="required"))
    assert world.stored() is None and not world.hosts.did("reload")


async def test_without_an_identity_service_a_name_never_opens():
    world = World(entry(), app("media", HOME))
    doc = world.new(sign_in=SignIn(mode="required"))["document"]
    # Stored by a version that let it (or the identity service was removed since).
    world.store.put("publication", doc["id"], {**doc, "state": "live"})
    steps = guard_of(world, "media.example.org")
    assert steps == [{"handle": [{"handler": "static_response", "status_code": 503,
                                  "body": caddy.NO_SIGN_IN_TEXT}], "terminal": True}]  # fmt: skip
    # Publishing anew says what is needed.
    world.store.delete("publication", doc["id"])
    with pytest.raises(service.EntryError, match="Users and sign-in"):
        await world.publish(sign_in=SignIn(mode="required"))


async def test_removing_a_publication_removes_its_guard():
    world, provider = signed_world()
    await world.publish(sign_in=SignIn(mode="required"))
    provider.calls.clear()
    p = {"publication": "pub-media-example-org"}
    result = await service.run(world.ctx, "publication.withdraw", p)
    assert provider.calls[-1][:2] == ("guard-remove", ["media.example.org"])
    assert provider.guards == {}
    # The way back protects it again before the entry serves it.
    await service.undo(world.ctx, "publication.withdraw", p, result)
    assert provider.guards == {"media.example.org": []}
    await service.run(world.ctx, "publication.remove", p)
    assert provider.guards == {} and world.stored() is None
    # A guard that cannot be removed now does not keep the name served: said, left over.
    await world.publish(sign_in=SignIn(mode="required"))
    provider.fail = "guard-remove"
    result = await service.run(world.ctx, "publication.remove", p)
    assert world.stored() is None and "still protects" in str(result["note"])


async def test_changing_the_sign_in_of_a_publication():
    world, provider = signed_world()
    await world.publish()
    assert provider.calls == []
    p = {"publication": "pub-media-example-org", "sign_in": {"mode": "required",
                                                             "groups": ["ops"]}}  # fmt: skip
    result = await service.run(world.ctx, "publication.sign_in", p)
    assert provider.guards == {"media.example.org": ["ops"]}
    assert world.stored()["sign_in"] == {"mode": "required", "groups": ["ops"]}
    assert await service.verify(world.ctx, "publication.sign_in", p, result)
    await service.undo(world.ctx, "publication.sign_in", p, result)
    assert provider.guards == {} and world.stored()["sign_in"]["mode"] == "none"


async def test_guards_without_publications_are_removed_by_the_reconciler():
    world, provider = signed_world()
    await world.publish(sign_in=SignIn(mode="required", groups=["family"]))
    provider.guards["old.example.org"] = []  # made by hand, or its publication went while away
    provider.guards["media.example.org"] = ["family", "guests"]
    assert await service.look_at_guards(world.ctx, force=True)
    [proposal] = guard.proposal(world.store, CATALOG)
    [step] = proposal["steps"]
    assert step.action == "entry.guards"
    assert step.params == {"add": {"media.example.org": ["family"]},
                           "remove": ["old.example.org"]}  # fmt: skip
    result = await service.run(world.ctx, "entry.guards", step.params)
    assert provider.guards == {"media.example.org": ["family"]}
    assert await service.verify(world.ctx, "entry.guards", step.params, result)
    assert guard.proposal(world.store, CATALOG) == []
    # A guard the publications need and the provider lost is added again.
    provider.guards.clear()
    await service.look_at_guards(world.ctx, force=True)
    [again] = guard.proposal(world.store, CATALOG)
    assert again["steps"][0].params == {"add": {"media.example.org": ["family"]}, "remove": []}
    # It asks at most every ten minutes.
    provider.calls.clear()
    await service.look_at_guards(world.ctx)
    assert provider.calls == []


async def test_the_identity_publication_is_never_guarded():
    world, _provider = signed_world()
    from opstend.workloads.models import Workload

    w = Workload.model_validate(world.store.get("workload", "sign-in"))
    doc = service.document(
        world.store, w, service="server", port=9000, hostname="auth.example.org", access=[],
        certificate="acme", max_upload_mb=16, user="anna", sign_in=SignIn(mode="required"),
    )  # fmt: skip
    problem = service.sign_in_problem(world.store, CATALOG, service.Publication.model_validate(doc))
    assert problem and "is where people sign in" in problem
    with pytest.raises(service.EntryError, match="is where people sign in"):
        await service.run(world.ctx, "publication.publish", {"publication": doc["id"],
                                                             "document": doc})  # fmt: skip
    # Stored anyway (by hand, or before): the entry never asks it about its own name.
    world.store.put("publication", doc["id"], {**doc, "state": "live"})
    steps = guard_of(world, "auth.example.org")
    assert steps[-1]["handle"][-1]["handler"] == "reverse_proxy"
    assert guard.wanted(world.store, CATALOG) == {}


async def test_changing_who_may_open_a_publication():
    world = World(entry(), app("media", HOME))
    await world.publish(access=["192.168.1.0/24"])
    p = {"publication": "pub-media-example-org", "access": []}
    result = await service.run(world.ctx, "publication.access", p)
    stored = world.stored()
    assert stored["access"] == [] and stored["public"]
    assert "remote_ip" not in json.dumps(world.desired().configs["entry"])
    assert await service.verify(world.ctx, "publication.access", p, result)
    await service.undo(world.ctx, "publication.access", p, result)
    assert world.stored()["access"] == ["192.168.1.0/24"] and not world.stored()["public"]
    assert "192.168.1.0/24" in json.dumps(world.desired().configs["entry"])
    # Ranges are checked again when the step runs, and written in one form.
    with pytest.raises(service.EntryError, match="not an address range"):
        await service.run(world.ctx, "publication.access", {**p, "access": ["everyone"]})
    await service.run(world.ctx, "publication.access", {**p, "access": ["10.8.0.5"]})
    assert world.stored()["access"] == ["10.8.0.5/32"]


async def test_behind_a_sign_in_the_target_is_still_asked_and_reported():
    # #874: the sign-in answers before the target is asked, so what the entry answers says
    # nothing about the way to the target.
    world, _provider = signed_world()
    await world.publish(sign_in=SignIn(mode="required"))
    assert guard_of(world, "media.example.org")[-1]["handle"], "a name behind sign-in"
    world.hosts.down = {world.stored()["target"]}
    await service.observe(world.ctx, force=True)
    status = world.stored()["status"]
    assert world.stored()["sign_in"]["mode"] == "required"
    assert status["serving"] is True
    assert status["target_reached"] is False and status["target_unreached"] == "timeout"
    assert "cannot reach the target" in status["error"]
    shown = service.shown(world.store, service.publications(world.store)[0], {}, CATALOG)
    assert shown["status"] == status, "what the page and Zorec read"
