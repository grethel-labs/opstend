"""The only capable host is gone: what each other host lacks, in words a person reads
(docs/design-requirements.md, 3.4)."""

from datetime import UTC, datetime, timedelta

import yaml

from opstend import i18n
from opstend.core.models import Facts, Host, HostDevice, Node, NodeState, Platform, Resources, Usage
from opstend.selfmanage import recovery
from opstend.workloads.catalog import Adapter
from opstend.workloads.models import Workload

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

ENGINE = """
id: engine
name: Engine
version: "1.0.0"
description: Runs local models.
resources: {cpus: 2, memory_mb: 28672}
first_start: {download_gb: 22.9}
services:
  - name: engine
    image: docker.io/library/nginx:1.27-alpine
    volumes: [{name: models, path: /models, backup: false}]
    requires:
      cpu_features: [avx2]
      devices:
        - {kind: gpu, vendor: [amd, intel], api: vulkan}
"""


def engine(**changes):
    w = Adapter.model_validate(yaml.safe_load(ENGINE)).instantiate("engine", "Engine", {}, {})
    return Workload.model_validate(
        {**w.model_dump(mode="json"), "state": "running", "host_id": "linux:gpu", **changes}
    )


def node(name, state=NodeState.HEALTHY, away=0, labels=None):
    return Node(
        features=["fence"],
        id=f"node-{name}",
        name=name,
        address="x",
        host_id=f"linux:{name}",
        state=state,
        last_seen=NOW - timedelta(minutes=away),
        labels=labels or {},
    )


def host(name, mem=65536, used=1000, gpu=False):
    return Host(
        id=f"linux:{name}",
        name=name,
        platform=Platform.LINUX,
        address="10.0.0.1",
        capacity=Resources(cpu_cores=8, memory_mb=mem),
        usage=Usage(memory_mb=used),
        tags=["arch=amd64"],
        devices=[HostDevice(id="/dev/dri/renderD128", kind="gpu", name="g",
                            path="/dev/dri/renderD128", vendor="1002")] if gpu else [],
        facts=Facts(cpu_features=["avx2"], labels={}),
    )  # fmt: skip


GONE = node("gpu", NodeState.DOWN, 30)


def propose(w, hosts, nodes, others=()):
    return recovery.propose(
        [x.model_dump(mode="json") for x in (w, *others)],
        [],
        nodes,
        hosts,
        NOW,
        lambda _id: w.name,
    )


def in_every_language(text):
    for lang in i18n.languages():
        if lang != "en":
            assert i18n.localize(text, lang) != str(text), lang


def test_nothing_qualifies_and_every_host_says_why():
    small = host("small", mem=16384, used=1500, gpu=True)
    plain = host("plain")
    [found] = propose(
        engine(), [host("gpu", gpu=True), small, plain], [GONE, node("small"), node("plain")]
    )
    assert not found.steps
    said = str(found.reason)
    assert said.startswith("gpu has not answered for 10 minutes. Engine needs ")
    assert "28 GB of memory" in said and "a GPU (AMD or Intel, with Vulkan)" in said
    assert "avx2" in said
    assert "small: only 12 GB of memory not yet promised to applications" in said
    assert "plain: engine: no free gpu of AMD / Intel" not in said  # it has none at all
    assert "plain: engine: no free gpu device" in said
    assert said.endswith("It starts again by itself when gpu is back")
    in_every_language(found.reason)
    # Memory that is used a little differently does not rewrite the incident each round.
    small.usage.memory_mb = 1600
    [again] = propose(
        engine(), [host("gpu", gpu=True), small, plain], [GONE, node("small"), node("plain")]
    )
    assert str(again.reason) == said


def test_hosts_that_may_not_take_it_say_that_too():
    hosts = [host("gpu", gpu=True), host("far", gpu=True), host("bare", gpu=True),
             host("down", gpu=True)]  # fmt: skip
    nodes = [GONE, node("far", labels={"external": "yes"}), node("down", NodeState.DOWN, 3)]
    [found] = propose(engine(), hosts, nodes)
    said = str(found.reason)
    assert "far: a managed host does not take over applications" in said
    assert "bare: OpsTend does not run on this host" in said
    assert "down: the host is not healthy" in said


def test_alone_in_the_fleet():
    [found] = propose(engine(), [host("gpu", gpu=True)], [GONE])
    assert "There is no other host in the fleet" in str(found.reason)
    in_every_language(found.reason)


def test_a_removed_host_does_not_come_back():
    [found] = propose(engine(), [host("plain")], [node("plain")])
    said = str(found.reason)
    assert "is no longer part of the fleet" in said and "by itself" not in said
    in_every_language(found.reason)


def test_what_uses_it_is_named():
    user = engine(
        id="gateway",
        name="Gateway",
        host_id="linux:plain",
        needs=None,
        devices=[],
        wiring=[
            {
                "slot": "ai-model", "url": "https://10.0.0.1:9444", "provider": "engine",
                "address": "10.0.0.1", "port": 9444, "key_name": "k", "secret_id": "s",
            }
        ],
    )  # fmt: skip
    [found] = propose(engine(), [host("plain")], [GONE, node("plain")], [user])
    assert str(found.reason).endswith("is back. Meanwhile Gateway does without it")
    in_every_language(found.reason)


def test_another_host_qualifies_and_the_wait_for_the_download_is_said():
    [found] = propose(
        engine(), [host("gpu", gpu=True), host("second", gpu=True)], [GONE, node("second")]
    )
    # It keeps no data that is backed up: it can start at once, and must fetch its model.
    assert found.steps[0].params == {"workload": "engine", "backup": "", "host": "linux:second"}
    assert "It must download 22.9 GB first; the volume models is not in the backup" in str(
        found.reason
    )
    volumes = engine()
    volumes.services[0].volumes.append(volumes.services[0].volumes[0].model_copy(
        update={"name": "state", "path": "/state", "backup": True}))  # fmt: skip
    from test_backups import made

    record = made("scheduled", 0)
    record.workload_id, record.node_id = "engine", "node-second"
    record.created_at = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
    [offer] = recovery.propose(
        [volumes.model_dump(mode="json")],
        [record.model_dump(mode="json")],
        [GONE, node("second")],
        [host("gpu", gpu=True), host("second", gpu=True)],
        NOW,
        lambda _id: "Engine",
    )
    assert offer.steps[0].params["host"] == "linux:second"
    said = str(offer.reason)
    assert "It must download 22.9 GB first; the volume models is not in the backup" in said
    in_every_language(offer.reason)


def test_the_architectures_of_the_adapter_count_without_being_passed():
    """A host failure asks the same question as a preview (it did not before)."""
    arm = host("arm", gpu=True)
    arm.tags = ["arch=riscv64"]
    nodes = [GONE, node("arm")]
    assert recovery.places(engine(), [arm], nodes, []) == []
    [candidate] = recovery.judged(engine(), [arm], nodes, [])
    assert "riscv64" in str(candidate.reasons[0])


def test_the_page_of_the_application_gets_the_reasons_too():
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        session = client.get("/api/session", headers={"accept-language": "de"}).json()
        client.headers.update({"x-csrf-token": session["csrf"], "accept-language": "de"})
        app = next(d for d in rt.store.list("workload") if d.get("state") == "running")
        w = engine(id="engine", host_id=app["host_id"])
        rt.store.put("workload", w.id, w.model_dump(mode="json"))
        found = client.get("/api/workloads/engine/recovery").json()
    assert found["hosts"] == []
    others = {o["name"]: o["reasons"] for o in found["others"]}
    assert others and all(others.values())
    assert any("Speicher" in r or "gpu" in r for reasons in others.values() for r in reasons)


async def test_the_incident_stays_while_the_host_is_away_and_ends_when_it_is_back():
    """Through the runtime: raised, kept while nothing can be done, gone with the return."""
    from opstend.config import Config
    from opstend.runtime import Runtime

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    await rt.start()
    try:
        fleet = rt.fleet()
        here = [n for n in fleet.nodes() if n.host_id][-1]
        w = engine(id="engine", host_id=here.host_id)
        rt.store.put("workload", w.id, w.model_dump(mode="json"))

        def mine():
            return [i for i in rt.incidents if i["target"] == "workload/engine"]

        async def seen(state, away):
            doc = rt.store.get("node", here.id)
            doc["state"] = state
            doc["last_seen"] = (datetime.now(UTC) - timedelta(minutes=away)).isoformat()
            rt.store.put("node", here.id, doc)
            await rt._reconcile()

        await seen("down", 30)
        [raised] = mine()
        assert raised["state"] == "needs_operator"
        assert "It starts again by itself when" in raised["detail"]
        # The reconciler ends the reason with a period of its own.
        for lang in i18n.languages():
            said = str(i18n.localize(dict(raised), lang)["detail"])
            assert ".." not in said, (lang, said)
        await seen("down", 31)
        assert [i["since"] for i in mine()] == [raised["since"]]
        await seen("healthy", 0)
        assert mine() == []
    finally:
        await rt.stop()
