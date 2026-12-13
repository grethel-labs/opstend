"""Sign-in in front of published names: the adapter field, the guard provider, and the
guards that follow the publications (contract C2).
"""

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
