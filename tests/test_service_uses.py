"""Applications that use services of the fleet: the adapter field `uses`.

The services are fakes that behave the way the advisories service does (one key per
client, found by comparing in constant time, switched off by name); what OpsTend does is
real: the contract check, the keys it asks for, the secrets, the variables in the plan,
the proxy and the host firewall, the changes of a service, and what a person is told.
Every write goes through the transport of the cluster (`wired.followed`).
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets as pysecrets
from functools import partial
from typing import Any

import httpx
import pytest
from pydantic import ValidationError, create_model

from opstend import actions, i18n, model_service, vulndata
from opstend.adapters.linux import Linux
from opstend.adapters.runner import Result
from opstend.builder import draft as drafting
from opstend.builder import trial
from opstend.cluster import wire
from opstend.config import Config
from opstend.core.models import Model, Node, NodeState
from opstend.deploy.spec import ServiceSpec
from opstend.entry import hostside
from opstend.runtime import FEATURES, Runtime
from opstend.workloads import holdback, isolation, plan, redefine, uses
from opstend.workloads.catalog import Adapter, ControlAction, load_builtin
from opstend.workloads.models import (
    Egress,
    Environment,
    NetworkPolicy,
    Use,
    Workload,
    WorkloadState,
)
from opstend.zorec.providers import Kind, ProviderConfig
from opstend.zorec.settings import AISettings
from test_vulnerability_data import _authority
from wired import followed

CA_PEM = _authority("10.0.0.5")[0]
DIGEST = "@sha256:" + "ab" * 32
VULN = "vulnerability-data"
AI = "ai-model"


# -- the services -------------------------------------------------------------------------------


class Keys:
    """A service that makes one key per client and finds a key in constant time."""

    def __init__(self, prefix: str = "adv_") -> None:
        self.prefix = prefix
        self.keys: dict[str, tuple[str, bool]] = {}  # name -> (token, revoked)
        self.scopes: dict[str, str] = {}
        self.asked: list[str] = []

    def add(self, name: str, scope: str = "read") -> str:
        if name in self.keys:
            raise RuntimeError(f"a key named {name!r} exists already (client_exists)")
        self.scopes[name] = scope
        token = self.prefix + pysecrets.token_urlsafe(32)
        self.keys[name] = (token, False)
        return token

    def revoke(self, name: str) -> None:
        """As `key revoke --scope read --if-exists`: a name it never saw is not an error."""
        if name in self.keys:
            self.keys[name] = (self.keys[name][0], True)

    def who(self, token: str) -> str | None:
        found = None
        for name, (known, revoked) in self.keys.items():
            if hmac.compare_digest(known.encode(), token.encode()) and not revoked:
                found = name
        return found

    def active(self) -> set[str]:
        return {name for name, (_, revoked) in self.keys.items() if not revoked}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        bearer = request.headers.get("authorization", "").removeprefix("Bearer ")
        self.asked.append(request.url.path)
        return httpx.Response(200 if self.who(bearer) else 401, json={})


def is_add(command: list[str]) -> bool:
    return "client-key-add" in command[:2] or command[2:3] == ["add"]


class Containers:
    """The live backend as far as this uses it: one-off commands beside a service."""

    def __init__(self) -> None:
        self.services: dict[str, Keys] = {}
        self.ran: list[tuple[str, list[str], str]] = []
        self.down: set[str] = set()

    def backup_ops(self) -> Containers:
        return self

    async def run_command(self, workload_id: str, command: list[str], service: str) -> str:
        self.ran.append((workload_id, list(command), service))
        if workload_id in self.down:
            raise RuntimeError("The command failed with code 125: no such container")
        keys = self.services[workload_id]
        name = command[-1]
        if is_add(command):
            scope = command[command.index("--scope") + 1] if "--scope" in command else "read"
            token = keys.add(name, scope)
            return (
                f"{token}\nkey {name!r} (read) created; it is not stored and cannot be shown again"
            )
        keys.revoke(name)
        return f"key {name!r} revoked"


class Machine:
    """A host: every command works, and what was run is kept."""

    def __init__(self) -> None:
        self.ran: list[tuple[list[str], bytes | None]] = []
        self.fail: str = ""

    async def run(self, argv, *, input_data=None, **kw):
        self.ran.append((list(argv), input_data))
        if self.fail and argv[-1] == "uses-apply":
            return Result(argv, 1, "", self.fail)
        return Result(argv, 0, "", "")


def provider_adapter(adapter_id: str, command: str, actions_: bool = True) -> Adapter:
    found = load_builtin()["advisories"].model_copy(update={"id": adapter_id})
    base = [a for a in found.actions if a.id not in (uses.ADD, uses.REVOKE)]
    if command == "gateway":  # as the gateway's adapter has them: OpsTend adds `--scope S NAME`
        extra = [
            ControlAction(id=uses.ADD, label="Make a key", service="server", command=["gateway", "client-key-add"]),
            ControlAction(id=uses.REVOKE, label="Revoke a key", service="server", command=["gateway", "client-key-revoke"]),
        ] if actions_ else []  # fmt: skip
        return found.model_copy(update={"actions": [*base, *extra]})
    extra = (
        [
            ControlAction(
                id=uses.ADD, label="Make a key", service="server",
                command=[command, "key", "add", "--scope", "read", "--"],
            ),
            ControlAction(
                id=uses.REVOKE, label="Revoke a key", service="server",
                command=[command, "key", "revoke", "--scope", "read", "--if-exists", "--"],
            ),
        ]
        if actions_
        else []
    )  # fmt: skip
    return found.model_copy(update={"actions": [*base, *extra]})


class World:
    def __init__(self, rt: Runtime, machines: dict[str, Machine]) -> None:
        self.rt = rt
        self.machines = machines
        self.containers = Containers()
        rt.backend = self.containers  # type: ignore[assignment]
        self.advisories = Keys()
        self.gateway = Keys("gw_")

    async def advisories_at(self, host: str = "linux:svc", actions_: bool = True) -> None:
        """The advisories service, run by OpsTend, and the slot pointed at it."""
        rt = self.rt
        self.containers.services["advisories"] = self.advisories
        adapter = provider_adapter("advisories", "advisories", actions_)
        rt.store.put(
            "workload",
            "advisories",
            {
                "id": "advisories", "name": "Advisories", "adapter": "advisories",
                "adapter_version": adapter.version, "state": "running", "host_id": host,
                "definition": adapter.model_dump(mode="json"),
                "services": [{"name": "server", "image": "x" + DIGEST,
                              "ports": [{"container": 8444, "exposure": "lan"}]}],
            },
        )  # fmt: skip
        await vulndata.save(rt, vulndata.Settings(provider="managed", workload="advisories",
                                                  address="https://10.0.0.5:8444", ca_pem=CA_PEM))  # fmt: skip
        await self.authority(CA_PEM)

    async def authority(self, ca_pem: str) -> None:
        every = {"advisories": {"url": "https://x", "ca_pem": ca_pem, "at": 1}}
        await self.rt.write({"op": "meta", "key": vulndata.CONNECTION, "value": json.dumps(every)})

    async def gateway_at(self, host: str = "linux:svc", actions_: bool = True) -> None:
        """The AI gateway, run by OpsTend, and Zorec pointed at it."""
        rt = self.rt
        self.containers.services["gateway"] = self.gateway
        adapter = provider_adapter(
            "inference-gateway" if actions_ else "inference", "gateway", actions_
        )
        rt.store.put(
            "workload",
            "gateway",
            {
                "id": "gateway", "name": "AI gateway", "adapter": "inference-gateway",
                "adapter_version": adapter.version, "state": "running", "host_id": host,
                "definition": adapter.model_dump(mode="json"),
                "services": [{"name": "server", "image": "x" + DIGEST, "ports": []}],
            },
        )  # fmt: skip
        config = ProviderConfig(id="gw", label="Gateway", kind=Kind.OPENAI,
                                url="https://10.0.0.5:9445/v1", ca_pem=CA_PEM, model="local:m")  # fmt: skip
        await rt.save_ai(AISettings(enabled=True, providers=[config], active="gw"))
        await model_service.save(
            rt, model_service.Managed(workload="gateway", provider="gw", model="local:m")
        )

    def consumer(
        self,
        workload_id: str = "guard",
        slots: tuple[str, ...] = (VULN,),
        required: bool = False,
        egress: Egress = Egress.NONE,
        receiver: str | None = "app",
        scope: str | None = None,
    ) -> Workload:
        adapter = Adapter(
            id="guard", name="Guard", version="1.0.0", description="Checks repositories",
            services=[ServiceSpec(name="app", image="registry.example/guard:1.0" + DIGEST),
                      ServiceSpec(name="db", image="registry.example/db:1" + DIGEST)],
            uses=[
                Use(slot=s, required=required, service=receiver, **({"scope": scope} if scope and s == AI else {}))
                for s in slots
            ],
            network=NetworkPolicy(egress=egress),
        )  # fmt: skip
        w = adapter.instantiate(workload_id, "Guard", {}, {})
        w.environment, w.state, w.host_id = (
            Environment.PRODUCTION,
            WorkloadState.RUNNING,
            "linux:app",
        )
        self.rt.store.put("workload", w.id, w.model_dump(mode="json"))
        return w

    def stored(self, workload_id: str = "guard") -> Workload:
        return Workload.model_validate(self.rt.store.get("workload", workload_id))

    async def wire(self, workload_id: str = "guard", **more: Any) -> dict[str, Any]:
        """What the deploy step does: wire, and keep the fields with the application."""
        made = await uses.action(self.rt, "wire", {"workload": workload_id, "host": "linux:app",
                                                   **more})  # fmt: skip
        doc = self.rt.store.get("workload", workload_id)
        await self.rt.write({"op": "put", "kind": "workload", "id": workload_id,
                             "data": {**doc, **made["fields"]}})  # fmt: skip
        return made


@pytest.fixture
def world(tmp_path, monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)

    async def write(command):
        rt.store.apply(followed(wire.plain(command)))

    rt.write = write  # type: ignore[method-assign]
    rt.demo = False
    rt.data_dir = tmp_path
    for kind in ("finding", "workload", "host", "node", "secret", "publication"):
        for doc in rt.store.list(kind):
            rt.store.delete(kind, doc["id"])
    rt.store.set_meta(vulndata.CONFIG, "")
    machines = {"linux:svc": Machine(), "linux:app": Machine()}
    for host, address in (("linux:svc", "10.0.0.5"), ("linux:app", "10.0.0.6")):
        rt.store.put("host", host, {"id": host, "name": host.split(":")[1], "address": address,
                                    "platform": "linux"})  # fmt: skip
        rt.store.put("node", host, Node(id=host, name=host.split(":")[1], address=address,
                                        state=NodeState.HEALTHY, host_id=host,
                                        features=list(FEATURES)).model_dump(mode="json"))  # fmt: skip
    rt.machines = {h: Linux(h, "10.0.0.1", m) for h, m in machines.items()}  # type: ignore[assignment]
    w = World(rt, machines)
    monkeypatch.setattr(uses, "transport", httpx.MockTransport(w.advisories))
    return w


def kinds(lines: list[Any]) -> dict[str, str]:
    return {line.slot: line.state for line in lines}


# -- the contract -------------------------------------------------------------------------------


def adapter_with(*uses_: Any) -> dict[str, Any]:
    return {
        "id": "guard", "name": "Guard", "version": "1", "description": "d",
        "services": [{"name": "app", "image": "registry.example/guard:1.0" + DIGEST}],
        "uses": list(uses_),
    }  # fmt: skip


def test_an_adapter_names_the_services_it_uses_and_whether_it_needs_them():
    found = Adapter.model_validate(adapter_with({"slot": AI}, {"slot": VULN, "required": True}))
    assert [(u.slot, u.required, u.service) for u in found.uses] == [(AI, False, None), (VULN, True, None)]  # fmt: skip
    assert Adapter.model_validate(adapter_with()).uses == []


@pytest.mark.parametrize("slot", ["nonsense", "secrets", "public-entry", "advisories"])
def test_a_service_nobody_can_use_is_refused_and_the_error_says_which_are_there(slot):
    with pytest.raises(ValidationError) as refused:
        Adapter.model_validate(adapter_with({"slot": slot}))
    text = str(refused.value)
    assert f"'{slot}' is not a service an application can use" in text
    assert "ai-model, vulnerability-data" in text


def test_a_service_is_listed_once_and_its_receiver_exists():
    with pytest.raises(ValidationError, match="listed once"):
        Adapter.model_validate(adapter_with({"slot": AI}, {"slot": AI, "required": True}))
    with pytest.raises(ValidationError, match="unknown service ghost"):
        Adapter.model_validate(adapter_with({"slot": AI, "service": "ghost"}))
    with pytest.raises(ValidationError):  # a misspelled key is an error, not silently nothing
        Adapter.model_validate(adapter_with({"slot": AI, "requird": True}))


def test_the_check_for_adapters_people_and_models_write_refuses_it_too_with_a_clear_text():
    reply = json.dumps(adapter_with({"slot": "nonsense"}))
    found = drafting.check(reply, "", set(), "guard", None, by_person=True)
    assert any("not a service an application can use" in p for p in found.problems)


def test_the_published_schema_has_the_field_and_it_is_optional():
    schema = json.loads(open("docs/reference/adapter.schema.json").read())
    assert "uses" in schema["properties"] and "uses" not in schema.get("required", [])
    assert set(schema["$defs"]["Use"]["properties"]) == {
        "slot",
        "required",
        "service",
        "scope",
        "many",
    }
    assert schema["$defs"]["Use"]["required"] == ["slot"]


def test_adding_the_field_does_not_break_what_1x_promised():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("contract", Path("scripts/contract.py"))
    assert spec is not None and spec.loader is not None
    contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contract)
    kept = json.loads(Path("tests/contract/1.json").read_text())
    assert "adapter:uses" in kept["config"]
    assert contract.broken(kept, contract.api_now(), kept["config"], contract.config_now()) == []
    assert contract.unrecorded(kept, contract.api_now(), contract.config_now()) == []


def test_the_builtins_that_use_another_service():
    adapters = load_builtin()
    assert {a.id for a in adapters.values() if a.uses} == {
        "inference-gateway-remote",
        "repo-guard",
    }
    # Both optional, the model no farther than this machine: nothing to approve beyond it.
    assert adapters["repo-guard"].uses == [
        Use(slot="vulnerability-data", required=False, service="server"),
        Use(slot="ai-model", required=False, service="server", scope="local"),
    ]
    assert adapters["inference-gateway-remote"].uses == [
        Use(slot="ai-engine", required=False, many=True, service="gateway")
    ]


# -- an older node ---------------------------------------------------------------------------


def old_model(model: type, base: type) -> type:
    """What a node of the version before this one has: the same model without `uses`
    and `wiring` (see `Stored` for how it reads, `Model` for what it refuses)."""
    left = {
        n: (f.annotation, f) for n, f in model.model_fields.items() if n not in ("uses", "wiring")
    }
    return create_model("Old" + model.__name__, __base__=base, **left)  # type: ignore[call-overload]


def test_an_older_node_reads_the_record_of_an_application_that_uses_services(world):
    w = world.consumer()
    doc = w.model_dump(mode="json")
    assert doc["uses"] and "wiring" in doc
    from opstend.core.models import Stored

    old = old_model(Workload, Stored).model_validate(doc)
    assert old.id == "guard" and not hasattr(old, "wiring")
    # What it reads strictly is the adapter, kept in the record: that has no `uses`.
    assert "uses" not in doc["definition"]
    old_adapter = old_model(Adapter, Model)
    assert old_adapter.model_validate(doc["definition"]).id == "guard"


def test_an_adapter_that_uses_nothing_is_written_as_before_so_an_older_node_reads_it():
    plain = Adapter.model_validate(adapter_with()).model_dump(mode="json")
    assert "uses" not in plain
    assert old_model(Adapter, Model).model_validate(plain).id == "guard"
    said = Adapter.model_validate(adapter_with({"slot": AI})).model_dump(mode="json")
    assert said["uses"] == [{"slot": AI, "required": False, "service": None, "scope": "local"}]
    with pytest.raises(ValidationError):  # which is why it is held back (next test)
        old_model(Adapter, Model).model_validate(said)


async def test_an_adapter_that_uses_a_service_is_not_stored_while_an_older_node_is_there(world):
    rt = world.rt
    said = Adapter.model_validate(adapter_with({"slot": AI})).model_dump(mode="json")
    plain = Adapter.model_validate(adapter_with()).model_dump(mode="json")
    put = {"op": "put", "kind": "adapter", "id": "guard"}
    holdback.hold_back(rt, {**put, "data": said})  # every node knows it: stored
    node = rt.store.get("node", "linux:app")
    rt.store.put("node", "linux:app", {**node, "name": "oldie", "features": []})
    holdback.hold_back(rt, {**put, "data": plain})
    with pytest.raises(RuntimeError, match="Update OpsTend on these nodes first: oldie"):
        holdback.hold_back(rt, {**put, "data": said})
    holdback.hold_back(rt, {"op": "put", "kind": "workload", "id": "x", "data": {"uses": [1]}})


async def test_an_application_is_not_wired_while_an_older_node_is_there(world):
    await world.advisories_at()
    world.consumer()
    node = world.rt.store.get("node", "linux:app")
    world.rt.store.put("node", "linux:app", {**node, "name": "oldie", "features": []})
    out = await uses.wire(world.rt, world.stored())
    assert out.wired == [] and kinds(out.lines) == {VULN: "waiting"}
    assert "oldie" in str(out.lines[0].text) and world.containers.ran == []
    # ... and with the key required it is not started at all.
    world.consumer(required=True)
    with pytest.raises(RuntimeError, match="was not started"):
        await uses.action(world.rt, "wire", {"workload": "guard"})
    assert world.containers.ran == []
    assert uses.due(world.rt) == []


def test_a_host_whose_opstend_is_older_does_not_take_a_wired_application(world):
    from opstend.core.models import Host
    from opstend.selfmanage import recovery

    app = world.consumer()
    app.wiring = [  # as if wired
        uses.Wired(
            slot=VULN,
            url="https://10.0.0.5:8444",
            provider="advisories",
            address="10.0.0.5",
            port=8444,
            key_name="guard-1",
            secret_id="s",
        )
    ]
    nodes = [Node.model_validate(d) for d in world.rt.store.list("node")]
    hosts = [Host.model_validate(d) for d in world.rt.store.list("host")]
    hosts[0].id, hosts[1].id = "linux:svc", "linux:other"
    for h in hosts:
        h.capacity.cpu_cores, h.capacity.memory_mb = 4, 8000
    nodes.append(Node(id="n3", name="old", address="10.0.0.7", host_id="linux:other",
                      state=NodeState.HEALTHY, features=[]))  # fmt: skip
    nodes[0].host_id = "linux:svc"
    app.host_id = "linux:gone"
    where = recovery.places(app, hosts, nodes, [app])
    assert "linux:other" not in where
    app.wiring = []  # an application that uses no service may go there
    assert "linux:other" in recovery.places(app, hosts, nodes, [app])


# -- deploy: the address, the key of its own, the way ----------------------------------------------


async def test_deploying_gives_the_address_and_a_key_of_its_own_to_the_service_that_needs_it(world):
    await world.advisories_at()
    world.consumer()
    made = await world.wire()
    w = world.stored()
    (x,) = w.wiring
    assert (x.slot, x.url, x.provider, x.address, x.port) == (VULN, "https://10.0.0.5:8444", "advisories", "10.0.0.5", 8444)  # fmt: skip
    # The service made the key when OpsTend asked, once, for this application alone.
    assert world.containers.ran == [
        ("advisories", ["advisories", "key", "add", "--scope", "read", "--", x.key_name], "server")
    ]
    assert x.key_name.startswith("guard-") and world.advisories.active() == {x.key_name}
    # Variables of the receiving service only: the address, the authority, the key as a secret.
    env = {e.name: e for e in next(s for s in w.services if s.name == "app").env}
    assert env["OPSTEND_VULNERABILITY_DATA_URL"].value == "https://10.0.0.5:8444"
    assert env["OPSTEND_VULNERABILITY_DATA_TOKEN"].secret
    assert env["OPSTEND_VULNERABILITY_DATA_TOKEN"].value is None
    assert env["OPSTEND_VULNERABILITY_DATA_CA_FILE"].value == "/run/secrets/opstend-vulnerability-data-ca.pem"  # fmt: skip
    assert not any(e.name.startswith("OPSTEND_") for s in w.services if s.name == "db" for e in s.env)  # fmt: skip
    assert w.files == [{"service": "app", "path": "/run/secrets/opstend-vulnerability-data-ca.pem", "content": CA_PEM}]  # fmt: skip
    assert w.secrets == {"OPSTEND_VULNERABILITY_DATA_TOKEN": x.secret_id}
    assert made["outcome"].made == [x]


async def test_the_key_is_sealed_like_every_secret_of_the_application_and_shown_nowhere(
    world, caplog
):
    caplog.set_level(logging.DEBUG)
    await world.advisories_at()
    world.consumer()
    await world.wire()
    w = world.stored()
    token = world.advisories.keys[w.wiring[0].key_name][0]
    doc = world.rt.store.get("secret", w.wiring[0].secret_id)
    assert doc["owner"] == "workload/guard" and "sealed" in doc
    assert world.rt.vault.reveal(w.wiring[0].secret_id) == token  # OpsTend can start it
    for everything in (json.dumps(world.rt.store.get("workload", "guard")), json.dumps(doc),
                       json.dumps(world.rt.store.list("secret")), caplog.text,
                       repr(world.rt.store.get("workload", "guard"))):  # fmt: skip
        assert token not in everything


async def test_the_plan_opens_exactly_one_way_and_hands_the_key_over_as_a_secret(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    w = world.stored()
    assert w.through_proxy() and w.ways() == [("10.0.0.5", 8444)]
    steps = plan.podman_plan(w, "10.0.0.6", [])
    text = "\n".join(" ".join(c.argv) + "\n" + (c.stdin_text or "") for c in steps)
    # The key is a podman secret taken from the vault, and no step carries its value.
    token = world.advisories.keys[w.wiring[0].key_name][0]
    assert token not in text
    assert any(
        c.stdin_secret == w.wiring[0].secret_id and c.argv[:3] == ["podman", "secret", "create"]
        for c in steps
    )
    assert "target=OPSTEND_VULNERABILITY_DATA_TOKEN" in text
    assert "--env OPSTEND_VULNERABILITY_DATA_URL=https://10.0.0.5:8444" in text
    # The outbound proxy opens that address and that port, and nothing else.
    squid = next(c.stdin_text for c in steps if c.stdin_text and "http_port" in c.stdin_text)
    assert "acl way0 dst 10.0.0.5" in squid and "acl way0_port port 8444" in squid
    assert squid.count("http_access allow") == 2  # the allowlist (empty) and this one way
    assert "none.invalid" in squid
    assert any(
        c.argv[:3] == ["podman", "network", "create"] and "--internal" in c.argv for c in steps
    )
    lines = plan.isolation_summary(w)
    assert any("10.0.0.5" in str(x["text"]) and "8444" in str(x["text"]) for x in lines)


def test_a_service_that_hands_out_keys_is_reachable_from_its_own_host():
    """An application on the same host comes from another Podman network. Podman keeps
    isolated networks apart, also on the way to a published port, so the published ports
    of a service are on a network of their own that the host firewall closes instead."""

    def creates(adapter: Adapter) -> dict[str, list[str]]:
        w = adapter.instantiate("svc", "Svc", {}, {})
        return {
            c.argv[-1]: c.argv
            for c in plan.podman_plan(w, "10.0.0.5", [])
            if c.argv[:3] == ["podman", "network", "create"]
        }

    made = creates(provider_adapter("advisories", "advisories"))
    published = made["opstend-wl-svc-pub"]
    assert "isolate=true" not in published and "opstend.published=yes" in published
    assert "opstend-wl-svc-in" not in made, "an older isolated network is not reused"
    other = creates(load_builtin()["advisories"].model_copy(update={"actions": []}))
    assert "isolate=true" in other["opstend-wl-svc-in"] and "opstend-wl-svc-pub" not in other
    w = provider_adapter("advisories", "advisories").instantiate("svc", "Svc", {}, {})
    removed = [c.argv for c in plan.removal_plan(w)]
    assert ["podman", "network", "rm", "-f", "opstend-wl-svc-pub"] in removed
    assert ["podman", "network", "rm", "-f", "opstend-wl-svc-in"] in removed


async def test_the_host_firewall_gets_the_same_single_way_and_nothing_more(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    want = uses.reaches(world.rt)
    assert want == {"linux:app": {hostside.Reach(network="opstend-wl-guard-out", address="10.0.0.5", port=8444)}}  # fmt: skip
    await uses.sync_hosts(world.rt)
    ((argv, given),) = world.machines["linux:app"].ran
    assert argv == [uses.OPSTEND, "uses-apply"]
    rules = hostside.HostRules.model_validate_json(given)
    assert rules.guards == [] and [(r.network, r.address, r.port) for r in rules.reach] == [("opstend-wl-guard-out", "10.0.0.5", 8444)]  # fmt: skip
    assert world.machines["linux:svc"].ran == []
    # In the table it is one accepted way for that network, ahead of dropping private addresses.
    table = isolation.rules(
        [isolation.Network("podman9", False, "opstend-wl-guard-out"),
         isolation.Network("podman8", False, "opstend-wl-other-out")],
        rules,
    )  # fmt: skip
    assert 'iifname "podman9" ip daddr 10.0.0.5 tcp dport 8444 accept' in table
    assert 'podman8" ip daddr' not in table
    assert table.index('iifname "podman9" ip daddr 10.0.0.5') < table.index("drop")
    # Nothing to apply twice, and nothing left when the way is not needed any more.
    await uses.sync_hosts(world.rt)
    assert len(world.machines["linux:app"].ran) == 1 and not uses.stale_hosts(world.rt)
    await uses.unwire(world.rt, world.stored())
    doc = world.rt.store.get("workload", "guard")
    await world.rt.write({"op": "put", "kind": "workload", "id": "guard",
                          "data": {**doc, **uses.strip(world.stored()).model_dump(mode="json")}})  # fmt: skip
    await uses.sync_hosts(world.rt)
    assert hostside.HostRules.model_validate_json(world.machines["linux:app"].ran[-1][1]).reach == []  # fmt: skip


async def test_an_application_with_internet_gets_the_way_on_its_own_network(world):
    await world.advisories_at()
    world.consumer(egress=Egress.INTERNET)
    await world.wire()
    assert not world.stored().through_proxy()
    assert uses.reaches(world.rt) == {"linux:app": {hostside.Reach(network="opstend-wl-guard", address="10.0.0.5", port=8444)}}  # fmt: skip


def test_a_way_cannot_carry_anything_but_an_address_and_a_port():
    squid = plan._squid_config(["a.example.org"], [("10.0.0.5", 8444)])
    assert "acl way0 dst 10.0.0.5" in squid
    for bad in ("10.0.0.5\nhttp_access allow all", "example.org", "10.0.0.5/8", "::1"):
        with pytest.raises(ValidationError):
            uses.Wired(slot=VULN, url="u", provider="p", address=bad, port=1, key_name="k", secret_id="s")  # fmt: skip
    with pytest.raises(ValidationError):
        uses.Wired(slot=VULN, url="u", provider="p", address="10.0.0.5", port=70000, key_name="k", secret_id="s")  # fmt: skip
    long_id = "a" * 41
    hostside.Reach(network=f"opstend-wl-{long_id}-out", address="10.0.0.5", port=1)


async def test_the_deploy_step_wires_before_it_starts_and_keeps_the_wiring_with_the_application(
    world,
):
    await world.advisories_at()
    world.consumer()
    backend = actions.LiveBackend(
        world.rt.store, {}, {}, {"linux:app": world.rt.machines["linux:app"]}
    )
    backend.write, backend.vault = world.rt.write, world.rt.vault
    backend.uses = partial(uses.action, world.rt)
    await backend._workload("workload.deploy", {"workload": "guard", "host": "linux:app"})
    w = world.stored()
    assert len(w.wiring) == 1 and w.state == WorkloadState.RUNNING
    ran = [" ".join(argv) for argv, _ in world.machines["linux:app"].ran]
    assert any("target=OPSTEND_VULNERABILITY_DATA_TOKEN" in r for r in ran)
    assert any(r.endswith("uses-apply") for r in ran)  # the way is there before the start
    assert next(n for n, r in enumerate(ran) if r.endswith("uses-apply")) < next(
        n for n, r in enumerate(ran) if r.startswith("podman run") and "guard-app" in r
    )
    # The keys it replaced would be switched off now; none was.
    assert world.advisories.active() == {w.wiring[0].key_name}


# -- the service moves, is replaced, its key changes -----------------------------------------------


async def test_when_the_service_moves_the_application_is_connected_again_and_keeps_its_key(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    before = world.stored().wiring[0]
    assert uses.due(world.rt) == []
    # The service now runs on another host (and so at another address).
    world.rt.store.put("host", "linux:svc", {"id": "linux:svc", "name": "svc", "address": "10.0.0.7", "platform": "linux"})  # fmt: skip
    world.containers.ran.clear()
    (item,) = uses.due(world.rt)
    assert item["workload"] == "guard" and "another address" in item["reason"]
    from opstend.selfmanage.service_uses import propose

    (proposal,) = propose([item], lambda i: "Guard")
    assert proposal.steps[0].action == "workload.rewire" and proposal.key == "rewire:guard"
    assert proposal.title == "Connect Guard to the services it uses"
    await world.wire()
    after = world.stored().wiring[0]
    assert (after.address, after.url) == ("10.0.0.7", "https://10.0.0.7:8444")
    assert (after.key_name, after.secret_id) == (before.key_name, before.secret_id)
    assert world.containers.ran == []  # no key was made or switched off
    assert uses.due(world.rt) == []
    w = world.stored()
    env = {e.name: e.value for s in w.services if s.name == "app" for e in s.env}
    assert env["OPSTEND_VULNERABILITY_DATA_URL"] == "https://10.0.0.7:8444"
    assert uses.reaches(world.rt) == {"linux:app": {hostside.Reach(network="opstend-wl-guard-out", address="10.0.0.7", port=8444)}}  # fmt: skip


async def test_a_service_that_is_another_one_gets_a_new_key_and_the_old_one_is_switched_off(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]
    # The service was installed again: a new authority, an empty key store.
    world.advisories.keys.clear()
    new_ca = _authority("10.0.0.5")[0]
    await world.authority(new_ca)
    (item,) = uses.due(world.rt)
    assert "another one" in item["reason"]
    made = await world.wire()
    second = world.stored().wiring[0]
    assert second.key_name != first.key_name and second.ca_pem == new_ca
    assert world.advisories.active() == {second.key_name}
    # Nothing is switched off before the change worked; then the old key goes, with its secret.
    assert made["outcome"].old == [first] and world.rt.store.get("secret", first.secret_id)
    await uses.action(world.rt, "done", made)
    assert world.rt.store.get("secret", first.secret_id) is None
    assert any(a[1][2] == "revoke" and a[1][-1] == first.key_name for a in world.containers.ran)


async def test_giving_new_keys_switches_the_old_ones_off_only_after_the_change_worked(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]
    old_token = world.rt.vault.reveal(first.secret_id)
    made = await world.wire(rotate=True)
    second = world.stored().wiring[0]
    new_token = world.rt.vault.reveal(second.secret_id)
    assert second.key_name != first.key_name and new_token != old_token
    assert world.advisories.who(old_token) == first.key_name  # still works while it is switched
    assert world.advisories.who(new_token) == second.key_name
    await uses.action(world.rt, "done", made)
    assert world.advisories.who(old_token) is None and world.advisories.who(new_token)
    assert world.rt.store.get("secret", first.secret_id) is None
    assert world.rt.store.get("secret", second.secret_id)


async def test_a_change_that_fails_leaves_the_application_its_old_key_and_removes_the_new_one(
    world,
):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]

    class Ops:
        """What `workload.rewire` uses: the careful path, here failing at the switch."""

        def running(self, workload_id):
            return world.stored(workload_id)

        async def configure(self, current, target, untried=False):
            assert target.wiring[0].key_name != first.key_name
            raise RuntimeError("it did not work on a copy")

    backend = actions.LiveBackend(world.rt.store, {}, {}, {})
    backend.uses = partial(uses.action, world.rt)
    with pytest.raises(RuntimeError, match="copy"):
        await backend._rewire(Ops(), {"workload": "guard", "rotate": True})
    assert world.advisories.active() == {first.key_name}
    assert world.stored().wiring == [first]
    assert [s for s in world.rt.store.list("secret")] != [] and len(world.rt.store.list("secret")) == 1  # fmt: skip


async def test_the_job_connects_the_application_through_the_careful_path(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]
    world.rt.store.put("host", "linux:svc", {"id": "linux:svc", "name": "svc", "address": "10.0.0.7", "platform": "linux"})  # fmt: skip
    tried: list[Workload] = []

    class Ops:
        def running(self, workload_id):
            return world.stored(workload_id)

        async def configure(self, current, target, untried=False):
            tried.append(target)
            return {}

    backend = actions.LiveBackend(world.rt.store, {}, {}, {})
    backend.uses = partial(uses.action, world.rt)
    result = await backend._rewire(Ops(), {"workload": "guard"})
    assert result == {"connected": 1}
    assert tried[0].wiring[0].url == "https://10.0.0.7:8444"
    assert tried[0].wiring[0].key_name == first.key_name
    assert "workload.rewire" in actions.BACKUP_ACTIONS and "workload.rewire" in actions.REBUILDS


async def test_a_key_the_service_refuses_is_found_and_the_application_gets_another(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    asked: dict[str, float] = {}
    assert await uses.check_keys(world.rt, asked) == set()
    assert world.advisories.asked == ["/v1/status"]
    world.advisories.keys.clear()  # the service lost its keys
    asked.clear()
    refused = await uses.check_keys(world.rt, asked)
    assert refused == {"guard"}
    (item,) = uses.due(world.rt, refused)
    assert "no longer accepts the key of Guard" in item["reason"]
    # The next round asks again (until it is mended), not only after ten minutes.
    assert await uses.check_keys(world.rt, asked) == {"guard"}
    # A service that does not answer proves nothing.
    world.advisories.keys.clear()
    asked.clear()
    uses.transport = httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert await uses.check_keys(world.rt, asked) == set()


async def test_a_service_that_is_away_changes_nothing_for_the_application(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]
    world.rt.store.put("workload", "advisories", {**world.rt.store.get("workload", "advisories"), "state": "stopped"})  # fmt: skip
    assert uses.due(world.rt) == []
    out = await uses.wire(world.rt, world.stored())
    assert out.wired == [first] and kinds(out.lines) == {VULN: "stopped"}
    assert out.made == [] and out.old == []


# -- removal ----------------------------------------------------------------------------------------


async def test_removing_the_application_switches_its_key_off_and_deletes_it(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    x = world.stored().wiring[0]
    token = world.rt.vault.reveal(x.secret_id)
    backend = actions.LiveBackend(
        world.rt.store, {}, {}, {"linux:app": world.rt.machines["linux:app"]}
    )
    backend.write, backend.vault = world.rt.write, world.rt.vault
    backend.uses = partial(uses.action, world.rt)
    backend.backup_ops = lambda *a: type("Ops", (), {"purge": staticmethod(lambda w: _async({}))})()  # type: ignore[method-assign,assignment]
    await backend._workload("workload.remove", {"workload": "guard", "purge": False})
    assert world.advisories.who(token) is None and world.advisories.active() == set()
    assert world.rt.store.get("secret", x.secret_id) is None
    w = world.stored()
    assert w.state == WorkloadState.REMOVED and w.wiring == [] and w.secrets == {}
    assert not any(e.name.startswith("OPSTEND_") for s in w.services for e in s.env)


async def _async(value):
    return value


async def test_removing_with_its_data_does_the_same_and_a_service_that_is_away_is_asked_again(
    world,
):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    x = world.stored().wiring[0]
    world.containers.down.add("advisories")  # the service cannot be reached just now
    await uses.unwire(world.rt, world.stored())
    assert world.rt.store.get("secret", x.secret_id) is None  # the application has no key any more
    assert world.advisories.active() == {x.key_name}  # but the service still holds it ...
    assert json.loads(world.rt.store.meta(uses.PENDING)) == [{"provider": "advisories", "key_name": x.key_name}]  # fmt: skip
    await uses.settle(world.rt)  # still away: still on the list
    assert world.advisories.active() == {x.key_name}
    world.containers.down.clear()
    await uses.settle(world.rt)  # ... until it is back
    assert world.advisories.active() == set() and json.loads(world.rt.store.meta(uses.PENDING) or "[]") == []  # fmt: skip


async def test_a_service_that_is_gone_took_its_keys_with_it(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    world.rt.store.delete("workload", "advisories")
    await uses.unwire(world.rt, world.stored())
    assert json.loads(world.rt.store.meta(uses.PENDING) or "[]") == []


# -- isolation between applications and between services --------------------------------------------


async def test_one_applications_key_opens_one_service_and_not_the_place_of_another(world):
    await world.advisories_at()
    await world.gateway_at()
    a = world.consumer("guard-a", (VULN, AI))
    world.consumer("guard-b", (VULN,))
    await world.wire("guard-a")
    await world.wire("guard-b")
    a, b = world.stored("guard-a"), world.stored("guard-b")
    token = {x.slot: world.rt.vault.reveal(x.secret_id) for x in a.wiring}
    token_b = world.rt.vault.reveal(b.wiring[0].secret_id)
    # Each application has its own key at the service ...
    by_slot = {x.slot: x for x in a.wiring}
    assert world.advisories.who(token[VULN]) == by_slot[VULN].key_name != b.wiring[0].key_name
    assert world.advisories.who(token_b) == b.wiring[0].key_name
    assert token[VULN] != token_b and by_slot[VULN].secret_id != b.wiring[0].secret_id
    # ... which does not open the other service ...
    assert world.gateway.who(token[VULN]) is None and world.advisories.who(token[AI]) is None
    assert world.gateway.who(token[AI]) == by_slot[AI].key_name
    # ... and switching one off leaves the other as it was.
    await uses.unwire(world.rt, a)
    assert world.advisories.who(token[VULN]) is None and world.gateway.who(token[AI]) is None
    assert world.advisories.who(token_b) == b.wiring[0].key_name
    # Neither application is told another's secret, and B has no way to the gateway.
    assert set(b.secrets) == {"OPSTEND_VULNERABILITY_DATA_TOKEN"}
    assert b.wiring[0].secret_id not in a.secrets.values()
    assert b.ways() == [("10.0.0.5", 8444)] and sorted(a.ways()) == [("10.0.0.5", 8444), ("10.0.0.5", 9445)]  # fmt: skip
    ways = uses.reaches(world.rt)["linux:app"]
    assert {r.network for r in ways} == {"opstend-wl-guard-a-out", "opstend-wl-guard-b-out"}
    assert {(r.network, r.port) for r in ways if r.network.endswith("guard-b-out")} == {("opstend-wl-guard-b-out", 8444)}  # fmt: skip


async def test_the_ai_service_is_used_through_the_gateways_own_address_and_authority(world):
    await world.gateway_at()
    world.consumer("zeta", (AI,))
    await world.wire("zeta")
    (x,) = world.stored("zeta").wiring
    assert (x.url, x.address, x.port, x.ca_pem) == ("https://10.0.0.5:9445/v1", "10.0.0.5", 9445, CA_PEM)  # fmt: skip
    env = {e.name for s in world.stored("zeta").services if s.name == "app" for e in s.env}
    assert {"OPSTEND_AI_MODEL_URL", "OPSTEND_AI_MODEL_TOKEN", "OPSTEND_AI_MODEL_CA_FILE"} <= env
    assert world.containers.ran[0][0] == "gateway"


async def test_the_application_cannot_ask_for_a_key_name_that_is_an_option(world):
    await world.advisories_at()
    world.consumer()
    for bad in ("--scope", "-h", "A b", "x;y", ""):
        with pytest.raises(ValueError, match="lowercase letters"):
            await uses._run(world.rt, "advisories", ControlAction(id="x", label="l", service="server", command=["a", "key", "add"]), bad)  # fmt: skip


async def test_trial_copies_and_sandboxes_get_no_key_and_no_way(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    w = world.stored()
    copy = trial.seal(w.model_copy(deep=True))
    assert copy.wiring == [] and copy.secrets == {} and copy.files == []
    assert not any(e.name.startswith("OPSTEND_") for s in copy.services for e in s.env)
    assert copy.ways() == [] and not copy.through_proxy()
    sandbox = Workload.model_validate({**w.model_dump(), "environment": "sandbox"})
    out = await uses.wire(world.rt, sandbox)
    assert out.wired == [] and out.lines == []
    assert uses.reaches(world.rt)["linux:app"]  # the real one still has its way


async def test_an_adapter_update_keeps_what_the_application_was_given(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    current = world.stored()
    new = Adapter.model_validate({
        **adapter_with({"slot": VULN, "service": "app"}), "version": "2",
        "services": [{"name": "app", "image": "registry.example/guard:2.0" + DIGEST},
                     {"name": "db", "image": "registry.example/db:1" + DIGEST}],
    })  # fmt: skip
    target, _notes = redefine.rebuilt(current, new, redefine.stored(current))
    assert target.wiring == current.wiring and target.secrets == current.secrets
    assert [u.slot for u in target.uses] == [VULN]
    assert "uses" not in target.definition
    env = {e.name for s in target.services if s.name == "app" for e in s.env}
    assert "OPSTEND_VULNERABILITY_DATA_TOKEN" in env


# -- no service, no key, or no right to give one -----------------------------------------------------


async def test_without_the_service_the_application_starts_without_and_the_person_is_told(world):
    world.consumer()
    out = await uses.wire(world.rt, world.stored())
    assert out.wired == [] and out.blocked == "" and kinds(out.lines) == {VULN: "missing"}
    said = str(out.lines[0].text)
    assert said == "There is no Vulnerability data service in this fleet yet. Set one up under System services."  # fmt: skip
    fields = await uses.action(world.rt, "wire", {"workload": "guard"})
    assert fields["fields"]["wiring"] == [] and world.containers.ran == []
    # It is said in every language, not only the one of the node.
    for lang in i18n.languages():
        assert i18n.localize(out.lines[0].text, lang)
    template = out.lines[0].text.template  # type: ignore[attr-defined]
    for lang in ("de", "es", "fr", "it"):
        assert i18n.localize(out.lines[0].text, lang) != said
        assert template in i18n.catalog(lang)
    # ... and when the service comes, the application is connected by itself.
    assert uses.due(world.rt) == []
    await world.advisories_at()
    (item,) = uses.due(world.rt)
    assert "available now" in item["reason"]
    shown = uses.status(world.rt, world.stored())
    assert shown[0]["connected"] is False and "available now" in str(shown[0]["text"])


async def test_a_service_it_needs_stops_it_before_anything_is_made(world):
    world.consumer(required=True)
    with pytest.raises(RuntimeError, match="Guard needs the Vulnerability data service and was not started: There is no"):  # fmt: skip
        await uses.action(world.rt, "wire", {"workload": "guard"})
    assert world.containers.ran == []
    blocked, notes = uses.preview(world.rt, world.stored())
    assert "cannot be installed yet" in blocked and notes == []
    assert i18n.localize(blocked, "fr") != blocked


async def test_a_second_service_missing_does_not_leave_a_key_behind_for_the_first(world):
    await world.advisories_at()
    adapter = world.consumer(slots=(VULN, AI))
    adapter.uses[1] = Use(slot=AI, required=True, service="app")
    world.rt.store.put("workload", "guard", adapter.model_dump(mode="json"))
    with pytest.raises(RuntimeError, match="needs the AI model service"):
        await uses.action(world.rt, "wire", {"workload": "guard"})
    assert world.advisories.active() == set()  # the key made for the first was switched off again
    assert world.rt.store.list("secret") == []


async def test_the_preview_says_what_a_person_gets_before_installing(world):
    await world.advisories_at()
    world.consumer(slots=(VULN, AI))
    blocked, notes = uses.preview(world.rt, world.stored())
    assert blocked == "" and len(notes) == 2
    assert "Is connected to the Vulnerability data service at https://10.0.0.5:8444, with a key of its own." in notes  # fmt: skip
    assert any(n.startswith("Starts without the AI model service") for n in notes)
    assert world.containers.ran == []  # a preview makes no key


async def test_a_service_not_run_by_opstend_cannot_give_each_application_a_key(world):
    await vulndata.save(world.rt, vulndata.Settings(provider="external", address="https://advisories.example"))  # fmt: skip
    world.consumer()
    out = await uses.wire(world.rt, world.stored())
    assert kinds(out.lines) == {VULN: "unable"} and "not run by OpsTend" in str(out.lines[0].text)
    assert world.containers.ran == []  # OpsTend's own key is never handed on


async def test_a_service_whose_adapter_cannot_make_keys_yet_is_not_given_a_shared_one(world):
    await world.advisories_at(actions_=False)
    world.consumer()
    out = await uses.wire(world.rt, world.stored())
    assert kinds(out.lines) == {VULN: "unable"}
    said = str(out.lines[0].text)
    assert "needs an update" in said and "action client-key-add" in said
    assert out.wired == [] and world.containers.ran == [] and world.rt.store.list("secret") == []
    assert i18n.localize(out.lines[0].text, "it") != said


def test_the_shipped_advisories_adapter_has_the_per_client_key_actions():
    shipped = load_builtin()["advisories"]
    assert {uses.ADD, uses.REVOKE} <= {a.id for a in shipped.actions}


async def test_an_older_advisories_adapter_still_explains_the_update_needed(world):
    """An installed older service still needs an update before client keys can be made."""
    await world.advisories_at(actions_=False)
    world.consumer()
    out = await uses.wire(world.rt, world.stored())
    assert out.blocked == "" and kinds(out.lines) == {VULN: "unable"}
    assert str(out.lines[0].text).startswith("The Vulnerability data service needs an update")
    for lang in ("de", "es", "fr", "it"):
        assert i18n.localize(out.lines[0].text, lang) != str(out.lines[0].text)
    fields = await uses.action(world.rt, "wire", {"workload": "guard"})
    assert fields["fields"]["wiring"] == []
    blocked, notes = uses.preview(world.rt, world.stored())
    assert blocked == "" and any("needs an update" in n for n in notes)
    world.consumer(required=True)
    with pytest.raises(
        RuntimeError, match="was not started: The Vulnerability data service needs an update"
    ):
        await uses.action(world.rt, "wire", {"workload": "guard"})
    blocked, _ = uses.preview(world.rt, world.stored())
    assert "needs an update" in blocked
    assert world.containers.ran == []


async def test_the_commands_of_the_service_are_run_as_it_documents_them(world):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    (x,) = world.stored().wiring
    assert world.containers.ran[0][1] == [
        "advisories",
        "key",
        "add",
        "--scope",
        "read",
        "--",
        x.key_name,
    ]
    await uses.unwire(world.rt, world.stored())
    assert world.containers.ran[1][1] == ["advisories", "key", "revoke", "--scope", "read", "--if-exists", "--", x.key_name]  # fmt: skip


async def test_switching_off_a_key_the_service_never_saw_is_done_and_not_asked_again(world):
    """The service was installed anew and lost its keys: its answer to the revoke is the
    same as for a key it switched off, and the list of keys to switch off stays empty."""
    await world.advisories_at()
    world.consumer()
    await world.wire()
    (x,) = world.stored().wiring
    world.advisories.keys.clear()
    await uses.unwire(world.rt, world.stored())
    assert json.loads(world.rt.store.meta(uses.PENDING) or "[]") == []
    ran = len(world.containers.ran)
    await uses.settle(world.rt)
    assert len(world.containers.ran) == ran and world.rt.store.get("secret", x.secret_id) is None


async def test_a_key_that_failed_to_be_made_is_not_left_behind_and_its_name_is_not_used_again(
    world,
):
    await world.advisories_at()
    world.consumer()
    real = world.containers.run_command
    lost = {"n": 0}

    async def reply_lost(workload_id, command, service):
        out = await real(workload_id, command, service)
        if is_add(command) and lost["n"] == 0:
            lost["n"] = 1  # the service made the key and the answer never came
            raise RuntimeError("The command failed with code 255: connection lost")
        return out

    world.containers.run_command = reply_lost  # type: ignore[method-assign]
    out = await uses.wire(world.rt, world.stored())
    assert kinds(out.lines) == {VULN: "unable"} and out.wired == []
    first = next(c[1][-1] for c in world.containers.ran if is_add(c[1]))
    assert world.advisories.active() == set()  # the name was switched off again
    assert world.rt.store.list("secret") == []
    await world.wire()  # a new try
    adds = [c[1][-1] for c in world.containers.ran if is_add(c[1])]
    assert len(adds) == 2 and len(set(adds)) == 2 and first != world.stored().wiring[0].key_name
    assert world.advisories.active() == {world.stored().wiring[0].key_name}
    assert json.loads(world.rt.store.meta(uses.PENDING) or "[]") == []
    # When it cannot be switched off either, the name waits in the list until it can.
    world.containers.down.add("advisories")
    world.consumer("other")
    out = await uses.wire(world.rt, world.stored("other"))
    assert [p["provider"] for p in json.loads(world.rt.store.meta(uses.PENDING))] == ["advisories"]


async def test_a_service_that_lost_its_keys_but_kept_its_authority_gets_the_application_a_new_one(
    world,
):
    await world.advisories_at()
    world.consumer()
    await world.wire()
    first = world.stored().wiring[0]
    world.advisories.keys.clear()  # the data volume is gone; the authority is the same
    asked: dict[str, float] = {}
    refused = await uses.check_keys(world.rt, asked)
    (item,) = uses.due(world.rt, refused)
    assert "no longer accepts the key of Guard" in str(item["reason"])
    for lang in ("de", "es", "fr", "it"):
        assert i18n.localize(item["reason"], lang) != str(item["reason"])
    from opstend.selfmanage.service_uses import propose

    (proposal,) = propose([item], lambda i: "Guard")
    assert proposal.steps[0].action == "workload.rewire"
    made = await world.wire()  # what the job does: not the same key again
    second = world.stored().wiring[0]
    assert second.key_name != first.key_name and second.secret_id != first.secret_id
    assert made["outcome"].old == [first] and world.advisories.active() == {second.key_name}
    await uses.action(world.rt, "done", made)
    assert (
        json.loads(world.rt.store.meta(uses.PENDING) or "[]") == []
    )  # the old name: nothing to do
    assert await uses.check_keys(world.rt, {}) == set()


async def test_a_service_that_prints_no_key_or_fails_is_reported_without_its_output(world):
    await world.advisories_at()
    world.consumer()

    async def odd(workload_id, command, service):
        return "Traceback (most recent call last):\n  secret-looking-value-0123456789abcdef"

    world.containers.run_command = odd  # type: ignore[method-assign]
    out = await uses.wire(world.rt, world.stored())
    assert kinds(out.lines) == {VULN: "unable"}
    assert "secret-looking" not in str(out.lines[0].text) and out.wired == []

    async def broken(workload_id, command, service):
        raise RuntimeError("The command failed with code 1: boom\n" + "x" * 500)

    world.containers.run_command = broken  # type: ignore[method-assign]
    out = await uses.wire(world.rt, world.stored())
    assert "did not make a key: The command failed with code 1: boom" in str(out.lines[0].text)
    assert len(str(out.lines[0].text)) < 400


async def test_an_address_that_is_not_ipv4_is_not_given_out(world):
    await world.advisories_at()
    await world.rt.write({"op": "put", "kind": "host", "id": "linux:svc", "data": {"id": "linux:svc", "name": "svc", "address": "svc.example.org", "platform": "linux"}})  # fmt: skip
    world.consumer()
    out = await uses.wire(world.rt, world.stored())
    assert kinds(out.lines) == {VULN: "unable"} and "IPv4" in str(out.lines[0].text)


async def test_the_api_and_the_incidents_say_what_is_missing(world):
    world.consumer(required=True)
    world.rt.demo = False
    found = world.rt._uses_incidents()
    assert [(i.id, str(i.title), str(i.severity)) for i in found] == [
        ("uses:guard:vulnerability-data", "Guard lacks a service it needs", "medium")
    ]
    assert "There is no Vulnerability data service" in str(found[0].detail)
    for lang in i18n.languages():
        assert i18n.localize(found[0].title, lang)


async def test_the_way_to_a_host_that_cannot_be_set_stops_the_change_and_the_key_is_given_back(
    world,
):
    await world.advisories_at()
    world.consumer()
    world.machines["linux:app"].fail = "no such command"
    with pytest.raises(RuntimeError, match="could not be set on linux:app: no such command"):
        await uses.action(world.rt, "wire", {"workload": "guard", "host": "linux:app"})
    assert world.advisories.active() == set()


def test_the_root_command_for_the_ways_takes_rules_on_stdin_and_keeps_them_apart(
    monkeypatch, capsys
):
    import io

    from opstend import cli

    rules = hostside.HostRules(
        reach=[hostside.Reach(network="opstend-wl-guard-out", address="10.0.0.5", port=8444)]
    )
    seen: list[tuple[hostside.HostRules, Any]] = []
    monkeypatch.setattr(
        hostside, "apply", lambda r, path=hostside.STATE: seen.append((r, path)) or "done"
    )
    monkeypatch.setattr("sys.stdin", io.StringIO(rules.model_dump_json()))
    assert cli.main(["uses-apply"]) == 0 and seen == [(rules, hostside.USES)]
    assert hostside.USES != hostside.STATE  # the entry's own rules are not touched
    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO('{"reach": [{"network": "x; drop", "address": "10.0.0.5", "port": 1}]}'),
    )
    with pytest.raises(ValidationError):
        cli.main(["uses-apply"])
    assert len(seen) == 1


def test_the_guards_of_the_ways_only_ever_close_and_need_root(monkeypatch):
    """The ways carry the guards of AI engines' ports. A guard can only drop."""
    guard = hostside.Guard(address="192.168.1.21", port=80, sources=("192.168.1.22",))
    assert all(
        line.endswith(" drop") for line in hostside.guard_lines(hostside.HostRules(guards=[guard]))
    )
    monkeypatch.setattr(hostside.os, "geteuid", lambda: 1000)
    with pytest.raises(PermissionError):
        hostside.apply(hostside.HostRules(guards=[guard]), hostside.USES)


# -- how far an application's key for the AI service reaches ------------------------------------


def test_the_least_is_the_default_and_only_the_ai_service_has_a_scope():
    assert Use(slot=AI).scope == "local" and Use(slot=VULN).scope is None
    for scope in ("local", "subscription", "cloud"):
        assert Use.model_validate({"slot": AI, "scope": scope}).scope == scope
    for bad in ("admin", "everything", "Cloud", ""):
        with pytest.raises(ValidationError):
            Use.model_validate({"slot": AI, "scope": bad})
    with pytest.raises(ValidationError, match="scope is for ai-model and directory only"):
        Adapter.model_validate(adapter_with({"slot": VULN, "scope": "local"}))
    found = Adapter.model_validate(adapter_with({"slot": AI, "scope": "cloud"}, {"slot": VULN}))
    assert [u.scope for u in found.uses] == ["cloud", None]


async def test_the_scope_reaches_the_service_as_a_fixed_argument_before_the_name(world):
    await world.gateway_at()
    world.consumer("quiet", (AI,))
    world.consumer("loud", (AI,), scope="cloud")
    await world.wire("quiet")
    await world.wire("loud")
    quiet, loud = world.stored("quiet").wiring[0], world.stored("loud").wiring[0]
    assert (quiet.scope, loud.scope) == ("local", "cloud")
    adds = [c[1] for c in world.containers.ran if is_add(c[1])]
    assert adds == [
        ["gateway", "client-key-add", "--scope", "local", "--", quiet.key_name],
        ["gateway", "client-key-add", "--scope", "cloud", "--", loud.key_name],
    ]
    assert world.gateway.scopes == {quiet.key_name: "local", loud.key_name: "cloud"}
    # The service of read keys is given no scope: its key can only read.
    await world.advisories_at()
    world.consumer("reader", (VULN,))
    await world.wire("reader")
    (x,) = world.stored("reader").wiring
    assert x.scope is None and world.containers.ran[-1][1] == ["advisories", "key", "add", "--scope", "read", "--", x.key_name]  # fmt: skip


async def test_no_free_text_reaches_the_command(world):
    await world.gateway_at()
    action = ControlAction(
        id="a", label="l", service="server", command=["gateway", "client-key-add"]
    )
    for bad in ("admin", "cloud --scope local", "--force", "local;", ""):
        with pytest.raises(ValueError, match="a scope is one of"):
            await uses._run(world.rt, "gateway", action, "guard-1", bad)
    assert world.containers.ran == []


async def test_a_scope_above_the_least_is_said_before_installing_and_on_the_page(world):
    await world.gateway_at()
    for scope, word in (("subscription", "subscriptions"), ("cloud", "cloud models")):
        w = world.consumer("loud", (AI,), scope=scope)
        (said,) = uses.warnings(w)
        assert word in said and "credit behind them" in said
        for lang in ("de", "es", "fr", "it"):
            assert i18n.localize(said, lang) != str(said)
        await world.wire("loud")
        lines = plan.isolation_summary(world.stored("loud"))
        assert {"ok": False, "text": said} in [{"ok": x["ok"], "text": x["text"]} for x in lines]
        shown = uses.status(world.rt, world.stored("loud"))
        assert shown[0]["scope"] == scope and str(shown[0]["may"]) == str(said)
    quiet = world.consumer("quiet", (AI,))
    assert uses.warnings(quiet) == [] and uses.status(world.rt, quiet)[0]["may"] == ""
    await world.wire("quiet")
    assert not any("subscriptions" in str(x["text"]) for x in plan.isolation_summary(world.stored("quiet")))  # fmt: skip
    assert uses.warnings(world.consumer("reader", (VULN,))) == []


async def test_a_new_scope_gets_a_new_key_after_a_person_approved_it(world):
    from opstend.selfmanage.service_uses import propose

    await world.gateway_at()
    world.consumer("zeta", (AI,))
    await world.wire("zeta")
    first = world.stored("zeta").wiring[0]
    assert uses.due(world.rt) == []
    # The adapter now asks for more: nothing changes until a person says yes.
    asked = world.consumer("zeta", (AI,), scope="cloud")
    asked.wiring = [first]
    world.rt.store.put("workload", "zeta", asked.model_dump(mode="json"))
    (item,) = uses.due(world.rt)
    assert item["ask"] is True and "has changed" in str(item["reason"])
    assert "cloud models" in str(item["reason"])
    for lang in ("de", "es", "fr", "it"):
        assert i18n.localize(item["reason"], lang) != str(item["reason"])
    (proposal,) = propose([item], lambda i: "Zeta")
    assert proposal.ask is True and proposal.steps[0].action == "workload.rewire"
    assert world.gateway.active() == {first.key_name}
    made = await world.wire("zeta")  # what the approved job does
    second = world.stored("zeta").wiring[0]
    assert (second.scope, second.key_name != first.key_name) == ("cloud", True)
    assert world.gateway.scopes[second.key_name] == "cloud" and made["outcome"].old == [first]
    assert world.gateway.who(world.rt.vault.reveal(first.secret_id)) == first.key_name  # until done
    await uses.action(world.rt, "done", made)
    assert world.gateway.active() == {second.key_name}
    assert uses.due(world.rt) == []


async def test_less_reach_needs_no_approval_but_still_a_new_key(world):
    from opstend.selfmanage.service_uses import propose

    await world.gateway_at()
    world.consumer("zeta", (AI,), scope="cloud")
    await world.wire("zeta")
    first = world.stored("zeta").wiring[0]
    narrow = world.consumer("zeta", (AI,))
    narrow.wiring = [first]
    world.rt.store.put("workload", "zeta", narrow.model_dump(mode="json"))
    (item,) = uses.due(world.rt)
    assert item["ask"] is False and propose([item], lambda i: "Zeta")[0].ask is False
    made = await world.wire("zeta")
    assert world.stored("zeta").wiring[0].scope == "local" and made["outcome"].old == [first]


async def test_an_application_that_asks_for_more_waits_for_a_person_also_when_the_service_comes_later(
    world,
):
    from opstend.selfmanage.service_uses import propose

    world.consumer("zeta", (AI,), scope="subscription")
    await world.gateway_at()
    (item,) = uses.due(world.rt)
    assert "available now" in str(item["reason"]) and item["ask"] is True
    assert propose([item], lambda i: "Zeta")[0].ask is True
    world.consumer("quiet", (AI,))
    assert {i["workload"]: i["ask"] for i in uses.due(world.rt)} == {"zeta": True, "quiet": False}


async def test_a_refused_key_is_replaced_without_asking_again_at_the_scope_a_person_approved(world):
    await world.gateway_at()
    world.consumer("zeta", (AI,), scope="cloud")
    await world.wire("zeta")
    world.gateway.keys.clear()
    uses.transport = httpx.MockTransport(world.gateway)
    refused = await uses.check_keys(world.rt, {})
    (item,) = uses.due(world.rt, refused)
    assert item["ask"] is False and "no longer accepts" in str(item["reason"])
    await world.wire("zeta")
    assert world.gateway.scopes[world.stored("zeta").wiring[0].key_name] == "cloud"


async def test_the_liveness_of_a_key_asks_the_models_list_and_a_revoked_key_gets_401(world):
    await world.gateway_at()
    world.consumer("zeta", (AI,))
    await world.wire("zeta")
    uses.transport = httpx.MockTransport(world.gateway)
    assert await uses.check_keys(world.rt, {}) == set()
    assert world.gateway.asked == ["/v1/models"]
    (x,) = world.stored("zeta").wiring
    world.gateway.revoke(x.key_name)
    assert await uses.check_keys(world.rt, {}) == {"zeta"}


async def test_a_gateway_that_is_only_an_engine_cannot_give_a_key_and_says_so(world):
    await world.gateway_at(actions_=False)  # adapter `inference`: llama.cpp, no per-client keys
    world.consumer("zeta", (AI,), scope="cloud")
    out = await uses.wire(world.rt, world.stored("zeta"))
    assert kinds(out.lines) == {AI: "unable"} and out.wired == []
    assert str(out.lines[0].text).startswith("The AI model service needs an update")
    assert world.containers.ran == [] and uses.warnings(world.stored("zeta"))


async def test_a_name_that_exists_is_never_asked_for_again(world):
    await world.gateway_at()
    world.consumer("zeta", (AI,))
    await world.wire("zeta")
    first = world.stored("zeta").wiring[0]
    await world.wire("zeta", rotate=True)
    second = world.stored("zeta").wiring[0]
    assert first.key_name != second.key_name
    # Were a name asked for twice, the service would refuse (exit 1, `client_exists`), and the
    # person is told, without the service's own words about the key.
    found = uses.provided(world.rt, AI)
    with pytest.raises(uses.Unavailable, match="did not make a key"):
        await uses.issue(world.rt, found, second.key_name, "local")


async def test_an_application_is_not_sent_to_an_address_the_certificate_does_not_name(world):
    """Found in the lab: a moved advisories service keeps its certificate, which names the
    old address. Connecting the application to the new one would look done and not work."""
    await world.advisories_at()
    world.consumer()
    await world.wire()
    await vulndata.remember_connection(
        world.rt,
        "advisories",
        {"url": "https://10.0.0.5:8444", "ca_pem": CA_PEM, "names": ["10.0.0.5"]},
    )
    doc = world.rt.store.get("workload", "advisories")
    world.rt.store.put("workload", "advisories", {**doc, "host_id": "linux:app"})
    assert uses.due(world.rt) == []
    w = world.stored()
    ((entry),) = uses.status(world.rt, w)
    assert entry["connected"] and "10.0.0.6" in str(entry["text"])
    assert uses.notes(world.rt, w) == [entry["text"]]  # the application's page says it
    sandbox = w.model_copy(update={"environment": Environment.SANDBOX})
    assert uses.notes(world.rt, sandbox) == []  # a sandbox is not connected at all
    # The connection was read again and the certificate names the new address.
    await vulndata.remember_connection(
        world.rt,
        "advisories",
        {"url": "https://10.0.0.6:8444", "ca_pem": CA_PEM, "names": ["10.0.0.6"]},
    )
    assert [x["workload"] for x in uses.due(world.rt)] == ["guard"]
    assert uses.notes(world.rt, w) == []


def test_the_page_says_the_same_reason_once(world, monkeypatch):
    """Found in the lab: with an older node both services gave the same sentence."""
    world.consumer()
    monkeypatch.setattr(uses, "status", lambda rt, w: [{"text": "Update first."}] * 2)
    w = world.stored()
    assert uses.notes(world.rt, w) == ["Update first."]
