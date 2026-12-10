"""AI engines as services of their own (docs/design-requirements.md, section 4): how the
gateway is given every engine, who may open an engine's ports, and what is held back."""

import json
from typing import Any

import pytest

from opstend import i18n
from opstend.core.models import Node
from opstend.deploy.spec import PortSpec, ServiceSpec
from opstend.entry import hostside
from opstend.runtime import FEATURES
from opstend.selfmanage import recovery
from opstend.system_services import Slot
from opstend.workloads import engines, holdback, isolation, uses
from opstend.workloads.catalog import Adapter, ControlAction
from opstend.workloads.models import (
    Egress,
    Emergency,
    NetworkPolicy,
    Use,
    Workload,
    WorkloadState,
)
from test_service_uses import DIGEST, Keys, World, adapter_with, world  # noqa: F401 - fixture
from test_vulnerability_data import _authority

SLOT = "ai-engine"
ENGINES = {"engine-a": ("linux:svc", "10.0.0.5"), "engine-b": ("linux:more", "10.0.0.7")}


def engine_adapter(adapter_id: str) -> Adapter:
    act = [
        ControlAction(id=uses.ADD, label="Make a key", service="engine",
                      command=["inference", "client-key-add"]),
        ControlAction(id=uses.REVOKE, label="Revoke a key", service="engine",
                      command=["inference", "client-key-revoke"]),
        ControlAction(id="connection", label="Connection", service="engine",
                      command=["inference", "connect", "--format", "json"]),
    ]  # fmt: skip
    ports = [PortSpec(container=9444, exposure="lan"), PortSpec(container=9446, exposure="lan")]
    return Adapter(
        id=adapter_id, name="Engine", version="1.0.0", description="d", provides=[Slot.AI_ENGINE],
        services=[ServiceSpec(name="engine", image="registry.example/engine:1" + DIGEST,
                              ports=ports)],
        actions=act,
    )  # fmt: skip


class Fleet:
    def __init__(self, world: World) -> None:  # noqa: F811
        self.world, self.rt = world, world.rt
        self.keys: dict[str, Keys] = {}
        self.named: dict[str, str] = {}  # engine -> the address its certificate names
        self.authorities: dict[str, str] = {}
        self.read: dict[str, float] = {}
        run = world.containers.run_command

        async def run_command(workload: str, command: list[str], service: str) -> str:
            if "connect" in command:
                address = self.named[workload]
                return json.dumps({"url": f"https://{address}:9444/v1",
                                   "ca_pem": self.authorities[workload]})  # fmt: skip
            return await run(workload, command, service)

        world.containers.run_command = run_command  # type: ignore[method-assign]
        self.rt.store.put("host", "linux:more", {"id": "linux:more", "name": "more",
                                                 "address": "10.0.0.7", "platform": "linux"})  # fmt: skip

    def engine(self, workload: str, host: str = "", state: str = "running") -> None:
        where, address = ENGINES[workload]
        adapter = engine_adapter("inference-engine-vulkan")
        w = adapter.instantiate(workload, workload.title(), {}, {})
        w.host_id, w.state = host or where, WorkloadState(state)
        self.rt.store.put("workload", workload, {**w.model_dump(mode="json"),
                                                 "definition": adapter.model_dump(mode="json")})  # fmt: skip
        self.keys[workload] = self.world.containers.services[workload] = (
            self.world.containers.services.get(workload) or Keys("e_")
        )
        self.named[workload] = address
        self.authorities.setdefault(workload, _authority(address)[0])

    def gateway(self, host: str = "linux:app", required: bool = False) -> None:
        adapter = Adapter(
            id="inference-gateway-remote", name="AI gateway", version="1.0.0", description="d",
            services=[ServiceSpec(name="gateway", image="registry.example/gw:1" + DIGEST)],
            uses=[Use(slot=SLOT, many=True, required=required)],
            network=NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=["api.example.org"]),
        )  # fmt: skip
        w = adapter.instantiate("gw", "AI gateway", {}, {})
        w.host_id, w.state = host, WorkloadState.RUNNING
        self.rt.store.put("workload", "gw", w.model_dump(mode="json"))

    async def refresh(self) -> None:
        await engines.refresh(self.rt, self.read)
        self.read.clear()

    async def wire(self) -> dict[str, Any]:
        await self.refresh()
        return await self.world.wire("gw")

    def env(self) -> dict[str, str]:
        service = self.world.stored("gw").services[0]
        return {e.name: e.value or "" for e in service.env if e.name.startswith("OPSTEND_")}

    def numbers(self) -> dict[str, int | None]:
        return {x.provider: x.index for x in self.world.stored("gw").wiring}


@pytest.fixture
def fleet(world) -> Fleet:  # noqa: F811
    return Fleet(world)


def everywhere(text: Any) -> None:
    for lang in i18n.languages():
        if lang != "en":
            assert i18n.localize(text, lang) != str(text), (lang, str(text))


def test_the_format():
    assert Adapter.model_validate(adapter_with({"slot": SLOT, "many": True})).uses[0].many
    for wrong in ({"slot": SLOT}, {"slot": "ai-model", "many": True}):
        with pytest.raises(ValueError, match="ai-engine"):
            Adapter.model_validate(adapter_with(wrong))
    # An earlier version reads stored adapters strictly: no key it does not know.
    plain = Adapter.model_validate(adapter_with({"slot": "ai-model"})).model_dump(mode="json")
    assert "many" not in plain["uses"][0]


async def test_the_gateway_is_given_every_engine_numbered(fleet):
    fleet.engine("engine-a")
    fleet.engine("engine-b")
    fleet.gateway()
    await fleet.wire()
    env = fleet.env()
    assert env == {
        "OPSTEND_AI_ENGINE_1_URL": "https://10.0.0.5:9444",
        "OPSTEND_AI_ENGINE_1_NAME": "engine-a",
        "OPSTEND_AI_ENGINE_1_CONTROL_PORT": "9446",
        "OPSTEND_AI_ENGINE_1_CA_FILE": "/run/secrets/opstend-ai-engine-1-ca.pem",
        "OPSTEND_AI_ENGINE_1_TOKEN": "",
        "OPSTEND_AI_ENGINE_2_URL": "https://10.0.0.7:9444",
        "OPSTEND_AI_ENGINE_2_NAME": "engine-b",
        "OPSTEND_AI_ENGINE_2_CONTROL_PORT": "9446",
        "OPSTEND_AI_ENGINE_2_CA_FILE": "/run/secrets/opstend-ai-engine-2-ca.pem",
        "OPSTEND_AI_ENGINE_2_TOKEN": "",
    }
    gateway = fleet.world.stored("gw")
    assert set(gateway.secrets) == {"OPSTEND_AI_ENGINE_1_TOKEN", "OPSTEND_AI_ENGINE_2_TOKEN"}
    assert gateway.ways() == [("10.0.0.5", 9444), ("10.0.0.5", 9446),
                              ("10.0.0.7", 9444), ("10.0.0.7", 9446)]  # fmt: skip
    assert uses.strip(gateway).services[0].env == [] and uses.strip(gateway).files == []
    assert uses.due(fleet.rt) == []


async def test_numbers_stay_when_engines_come_and_go(fleet):
    fleet.engine("engine-b")
    fleet.gateway()
    await fleet.wire()
    assert fleet.numbers() == {"engine-b": 1}
    fleet.engine("engine-a")
    await fleet.refresh()
    [due] = uses.due(fleet.rt)
    assert str(due["reason"]) == "The AI engine service is available now"
    await fleet.wire()
    assert fleet.numbers() == {"engine-b": 1, "engine-a": 2}
    key = next(x for x in fleet.world.stored("gw").wiring if x.provider == "engine-b").key_name
    fleet.rt.store.delete("workload", "engine-b")
    await fleet.refresh()
    [due] = uses.due(fleet.rt)
    assert "no longer there" in str(due["reason"])
    everywhere(due["reason"])
    made = await fleet.wire()
    await uses.done(fleet.rt, made["outcome"])
    assert fleet.numbers() == {"engine-a": 2}
    assert not any(k.startswith("OPSTEND_AI_ENGINE_1_") for k in fleet.env())
    assert key not in {x.key_name for x in fleet.world.stored("gw").wiring}


async def test_a_stopped_engine_keeps_its_place(fleet):
    fleet.engine("engine-a")
    fleet.gateway()
    await fleet.wire()
    fleet.engine("engine-a", state="stopped")
    assert uses.due(fleet.rt) == []
    await fleet.wire()
    assert fleet.numbers() == {"engine-a": 1}


async def test_without_an_engine_the_gateway_starts(fleet):
    fleet.gateway()
    made = await fleet.wire()
    assert made["outcome"].blocked == "" and fleet.env() == {}
    assert uses.waiting(fleet.rt) == []  # a choice, not a fault
    blocked, notes = uses.preview(fleet.rt, fleet.world.stored("gw"))
    assert not blocked and "Starts without the AI engine service" in str(notes[0])


async def test_a_certificate_that_names_another_address_is_said(fleet):
    fleet.engine("engine-a")
    fleet.named["engine-a"] = "10.9.9.9"
    fleet.gateway()
    await fleet.wire()
    assert fleet.env() == {}
    [(_, _, why)] = uses.waiting(fleet.rt)
    assert "10.0.0.5" in str(why.text) and "certificate" in str(why.text)
    everywhere(why.text)


# -- the port of an engine -------------------------------------------------------------------


def guarded(fleet: Fleet, host: str = "linux:svc") -> dict[int, hostside.Guard]:
    return {g.port: g for g in engines.guards(fleet.rt).get(host, [])}


def controllers(fleet: Fleet) -> None:
    fleet.rt.store.put("node", "c1", Node(id="c1", name="c1", address="10.0.0.2", voter=True,
                       features=list(FEATURES)).model_dump(mode="json"))  # fmt: skip


async def test_an_engine_nobody_uses_is_closed_but_for_the_controllers(fleet):
    controllers(fleet)
    fleet.engine("engine-a")
    found = guarded(fleet)
    assert sorted(found) == [9444, 9446]
    assert found[9444].address == "10.0.0.5" and found[9444].sources == ("10.0.0.2",)


async def test_only_the_hosts_that_use_it_may_open_it(fleet):
    controllers(fleet)
    fleet.engine("engine-a")
    fleet.gateway()
    await fleet.wire()
    assert guarded(fleet)[9444].sources == ("10.0.0.2", "10.0.0.6")
    assert guarded(fleet)[9444].networks == ()
    sent = [json.loads(data) for argv, data in fleet.world.machines["linux:svc"].ran
            if argv[-1] == "uses-apply"]  # fmt: skip
    assert {g["port"] for g in sent[-1]["guards"]} == {9444, 9446}
    assert not uses.stale_hosts(fleet.rt)


async def test_a_gateway_on_the_same_host_comes_through_its_own_network(fleet):
    fleet.engine("engine-a")
    fleet.gateway(host="linux:svc")
    await fleet.wire()
    guard = guarded(fleet)[9444]
    assert guard.networks == ("opstend-wl-gw-out",) and "10.0.0.5" not in guard.sources
    lines = hostside.guard_lines(hostside.HostRules(guards=[guard]),
                                 {"opstend-wl-gw-out": "podman3"})  # fmt: skip
    assert lines[0].startswith('iifname != { "podman3" } ip daddr 10.0.0.5 tcp dport 9444')
    # A network that is not there is not excepted: closed, not open.
    assert hostside.guard_lines(hostside.HostRules(guards=[guard]), {})[0].startswith("ip daddr")


def test_the_firewall_table_holds_the_guards(monkeypatch):
    guard = hostside.Guard(address="10.0.0.5", port=9444, sources=("10.0.0.6",))
    table = isolation.rules([], hostside.HostRules(guards=[guard]))
    assert "ip daddr 10.0.0.5 tcp dport 9444 ct state new ip saddr != { 10.0.0.6 } drop" in table
    # An agent of an earlier version reads the rules strictly.
    assert "networks" not in guard.model_dump(mode="json")


# -- an older node ---------------------------------------------------------------------------


async def test_nothing_while_an_older_node_is_there(fleet):
    old = Node(id="old", name="old-1", address="10.0.0.9", features=["service-uses"])
    fleet.rt.store.put("node", "old", old.model_dump(mode="json"))
    for data in (engine_adapter("x").model_dump(mode="json"),
                 adapter_with({"slot": SLOT, "many": True})):  # fmt: skip
        with pytest.raises(RuntimeError) as refused:
            holdback.hold_back(fleet.rt, {"op": "put", "kind": "adapter", "data": data})
        assert "old-1" in str(refused.value) and "AI engine" in str(refused.value)
        everywhere(refused.value.args[0])


def test_the_slot_is_shown_in_every_language(fleet):
    from opstend import system_services

    entry = next(e for e in system_services.overview(fleet.rt) if e["slot"] == SLOT)
    everywhere(entry["title"])


async def test_losing_the_last_engine_says_whether_anything_stands_in(fleet):
    fleet.engine("engine-a")
    fleet.gateway()
    await fleet.wire()
    apps = [Workload.model_validate(d) for d in fleet.rt.store.list("workload")]
    engine = fleet.world.stored("engine-a")
    said = recovery._no_local_models(engine, apps)
    assert str(said).startswith("The emergency path is off")
    everywhere(said)
    gateway = next(a for a in apps if a.id == "gw")
    gateway.emergency = [Emergency(alias="local:high", chain=["codex:default"], gateway="gw")]
    said = recovery._no_local_models(engine, apps)
    assert "mark as shareable" in str(said)
    everywhere(said)
    # With another engine running the gateway goes on with local models.
    fleet.engine("engine-b")
    await fleet.wire()
    apps = [Workload.model_validate(d) for d in fleet.rt.store.list("workload")]
    assert recovery._no_local_models(engine, apps) == ""
