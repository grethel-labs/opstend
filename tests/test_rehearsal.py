"""Trying a change on a copy: the same way out as the application, its caches, and the
time a first start that downloads much needs. Found in the lab: updating the model
service failed in its sandbox, which had no way out, while the new version downloaded
its model.
"""

import asyncio
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from opstend import actions
from opstend.adapters.runner import Result
from opstend.api.app import build_app
from opstend.builder import trial
from opstend.config import Config
from opstend.core.models import NodeState
from opstend.core.store import Store
from opstend.deploy.spec import EnvVar, VolumeSpec
from opstend.runtime import Runtime
from opstend.workloads import backups, first_start, transfer
from opstend.workloads.backups import VolumeCopy
from opstend.workloads.catalog import Adapter, load_builtin
from opstend.workloads.models import Egress, NetworkPolicy
from opstend.workloads.plan import podman_plan, removal_plan
from opstend.workloads.update_ops import UpdateOps
from test_app_updates import NEW, Updating, news
from test_backups import BID, app, cluster, new_record, operations, sides

ALLOWED = ["huggingface.co", "*.hf.co"]


def allowlisted(**changes):
    return app(network={"egress": "allowlist", "egress_hosts": ALLOWED}, **changes)


# --- what the copy may reach --------------------------------------------------------------


def test_a_copy_gets_the_way_out_of_the_application_and_never_the_local_network():
    policy = trial.same_way_out(NetworkPolicy(egress=Egress.ALLOWLIST, egress_hosts=ALLOWED))
    assert (policy.egress, policy.egress_hosts, policy.lan) == (Egress.ALLOWLIST, ALLOWED, False)
    open_ = trial.same_way_out(NetworkPolicy(egress=Egress.INTERNET, lan=True))
    assert (open_.egress, open_.lan) == (Egress.INTERNET, False)
    assert trial.same_way_out(NetworkPolicy()).egress == Egress.NONE
    # Without a policy of an application in operation it reaches nothing (adapters a
    # model wrote are tried like that).
    assert trial.seal(allowlisted()).network.egress == Egress.NONE


def test_the_copys_plan_has_the_applications_allowlist_and_nothing_else():
    w = allowlisted(address="192.168.1.9/24", connections=[
        {"to_workload": "db2", "to_service": "db", "port": 5432}
    ])  # fmt: skip
    w.network.lan = True
    copy = trial.seal(w.model_copy(deep=True), w.network)
    plan = podman_plan(copy, "127.0.0.1", [], start=False)
    commands = [" ".join(c.argv) for c in plan]
    config = next(c.stdin_text for c in plan if "egress-config" in " ".join(c.argv))
    assert "acl allowed dstdomain huggingface.co .hf.co" in (config or "")
    assert "http_access deny all" in (config or "")
    # Its own network is internal; only the proxy has a way out, which is closed to
    # private addresses (no `opstend.lan` label, see `isolation.rules`).
    assert any("--internal" in c and c.endswith(copy.network_name) for c in commands)
    assert any(c.endswith(f"{copy.network_name}-out") for c in commands)
    assert not any("opstend.lan=yes" in c for c in commands)
    assert not any("--publish" in c or "service-address" in c for c in commands)
    assert not any("opstend-link-" in c for c in commands), "no path to other applications"
    assert any("HTTPS_PROXY=http://egress:3128" in c for c in commands)


def test_removing_a_copy_takes_its_proxy_networks_secrets_and_volumes():
    w = allowlisted(files=[{"service": "web", "path": "/etc/notes.conf", "content": "x"}])
    copy = trial.seal(w.model_copy(deep=True), w.network)
    copy.id = "upd-notes"
    commands = [" ".join(c.argv) for c in removal_plan(copy, purge_data=True)]
    for gone in (
        "podman rm -f upd-notes-egress",
        "podman network rm -f opstend-wl-upd-notes-out",
        "podman network rm -f opstend-wl-upd-notes",
        "podman secret rm opstend-upd-notes-egress-config",
        "podman secret rm opstend-upd-notes-file-web-0",
        "podman volume rm -f opstend-upd-notes-cache",
        "podman volume rm -f opstend-upd-notes-db",
    ):
        assert gone in commands, gone


# --- an update tried on a copy ------------------------------------------------------------


def updating(monkeypatch, w, adapters=None, **machine):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    copied: list[tuple] = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    store.put("workload", w.id, w)
    store.put("app_update", w.id, news("minor"))
    source, storage = sides(log)
    source.runner = machine.pop("runner", None) or Updating(log, "a", **machine)

    async def pull(target, volume, source_node, out, into):
        copied.append((volume, source_node, target, into))
        log.append(f"copy {volume} {source_node}->{target} into {into.get('into')}")
        return {"manifest": {"files": {".": []}}, "bytes": 10, "files": 1}

    base = operations(log, store, source, storage, pull)
    said: list[str] = []

    async def say(text, _share):
        said.append(str(text))

    ops = UpdateOps(
        **{k: getattr(base, k) for k in ("store", "write", "vault", "pull", "side", "restore_checks")},
        adapters=(lambda: adapters) if adapters is not None else None,
        say=say,
    )  # fmt: skip
    return log, copied, said, store, ops


def sandbox_commands(log, prefix):
    return [x for x in log if x.startswith("a: podman") and prefix in x]


async def test_an_update_is_tried_with_the_applications_allowlist_and_cleaned_up(monkeypatch):
    log, _copied, _said, store, ops = updating(monkeypatch, allowlisted())
    await ops.update("notes", {"web": NEW})
    assert store.get("workload", "notes")["services"][1]["image"] == NEW
    commands = sandbox_commands(log, "vfy-")
    sandbox = re.search(r"vfy-[0-9a-f]{12}", " ".join(commands)).group(0)  # type: ignore[union-attr]
    assert f"a: podman secret create opstend-{sandbox}-egress-config -" in commands
    assert any(f"--name {sandbox}-egress" in c for c in commands), "its own outbound proxy"
    assert any(c.endswith(f"opstend-wl-{sandbox}-out") and "isolate=true" in c for c in commands)
    # The proxy answers before the application starts: it downloads at its start.
    started = at_line(log, f"podman start {sandbox}-egress")
    asked = next(  # the fake host logs each probe as a check of the network
        i for i, x in enumerate(log) if i > started and x == f"a: check opstend-wl-{sandbox}"
    )
    assert started < asked < at_line(log, f"podman start {sandbox}-web")
    # Everything of the copy is gone afterwards: containers, proxy, networks, volumes.
    for gone in (
        f"podman rm -f {sandbox}-egress",
        f"podman network rm -f opstend-wl-{sandbox}-out",
        f"podman network rm -f opstend-wl-{sandbox}",
        f"podman secret rm opstend-{sandbox}-egress-config",
        f"podman volume rm -f opstend-{sandbox}-cache",
        f"podman volume rm -f opstend-{sandbox}-db",
    ):
        assert f"a: {gone}" in log, gone


async def test_an_application_without_a_way_out_is_tried_without_one(monkeypatch):
    log, _copied, _said, _store, ops = updating(monkeypatch, app())
    await ops.update("notes", {"web": NEW})
    commands = [c for c in sandbox_commands(log, "vfy-") if " rm " not in c]
    assert commands and not any("egress" in c or "-out" in c for c in commands)
    assert any("network create" in c and "--internal" in c for c in commands)


async def test_the_copy_gets_the_applications_caches_and_never_more_room(monkeypatch):
    log, copied, _said, _store, ops = updating(monkeypatch, allowlisted())
    await ops.update("notes", {"web": NEW})
    caches = [c for c in copied if c[0] == "opstend-notes-cache"]
    assert len(caches) == 1
    _volume, source_node, target, into = caches[0]
    assert source_node == target == "node-a", "a copy on the application's own host"
    assert re.fullmatch(r"opstend-vfy-[0-9a-f]{12}-cache", into["into"])
    assert into["keep_free"] is True
    # The cache is copied before the copy starts, and never from a backup.
    assert at_line(log, "copy opstend-notes-cache") < at_line(log, "podman start vfy-")


def at_line(log, text):
    return next(i for i, line in enumerate(log) if text in line)


async def test_a_cache_the_application_does_not_have_stays_empty(monkeypatch):
    class Without(Updating):
        async def run(self, argv, **kw):
            if argv[:3] == ["podman", "volume", "exists"] and argv[3] == "opstend-notes-cache":
                return Result(argv, 1, "", "")
            return await super().run(argv, **kw)

    log: list[str] = []
    _log, copied, _said, _store, ops = updating(
        monkeypatch, allowlisted(), runner=Without(log, "a")
    )
    await ops.update("notes", {"web": NEW})
    assert not [c for c in copied if c[0] == "opstend-notes-cache"]


async def test_an_application_without_backed_up_data_is_tried_with_its_way_out(monkeypatch):
    w = allowlisted()
    w.services = [w.services[1]]  # only the cache: nothing to back up
    log, copied, _said, _store, ops = updating(monkeypatch, w)
    await ops.update("notes", {"web": NEW})
    commands = sandbox_commands(log, "upd-notes")
    name = re.search(r"upd-notes-[0-9a-f]{6}", " ".join(commands)).group(0)  # type: ignore[union-attr]
    assert f"a: podman secret create opstend-{name}-egress-config -" in commands
    assert [c[3]["into"] for c in copied] == [f"opstend-{name}-cache"]
    assert f"a: podman rm -f {name}-egress" in log
    assert f"a: podman volume rm -f opstend-{name}-cache" in log
    assert _store.list(backups.SANDBOX) == [], "nothing left for a new leader to remove"


async def test_a_new_leader_removes_a_copy_nobody_works_on(monkeypatch):
    w = allowlisted()
    log, _copied, _said, store, ops = updating(monkeypatch, w)
    sandbox = trial.seal(w.model_copy(deep=True), w.network)
    sandbox.id = "upd-notes"
    doc = {"id": sandbox.id, "workload": "notes", "sandbox": sandbox.model_dump(mode="json")}
    store.put(backups.SANDBOX, sandbox.id, doc)
    await ops.recover({"workload/notes"})
    assert store.list(backups.SANDBOX) and "a: podman rm -f upd-notes-egress" not in log
    await ops.recover(set())
    assert not store.list(backups.SANDBOX)
    assert "a: podman rm -f upd-notes-egress" in log
    assert "a: podman network rm -f opstend-wl-upd-notes-out" in log


async def test_a_restore_test_reaches_what_the_application_reaches(monkeypatch):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = []
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    w = allowlisted()
    store.put("workload", w.id, w)
    record = new_record(w)
    record.state = "complete"
    record.volumes = [VolumeCopy(volume="opstend-notes-db", name="db")]
    store.put("backup", record.id, record)
    source, storage = sides(log)
    copied: list[str] = []

    async def pull(target, volume, source_node, out, into):
        copied.append(f"{volume} -> {into.get('into')}")
        return {"manifest": {"files": {}}, "bytes": 1, "files": 1}

    ops = operations(log, store, source, storage, pull)
    test = await ops.verify(record.id)
    assert test.ok
    assert f"opstend-notes-cache -> opstend-vfy-{BID}-cache" in copied
    assert f"a: podman secret create opstend-vfy-{BID}-egress-config -" in log
    assert f"a: podman rm -f vfy-{BID}-egress" in log
    assert store.get("backup", record.id)["sandbox"] is None


# --- a first start that takes long ----------------------------------------------------------


def notes_adapter(**first):
    return Adapter.model_validate(
        {
            "id": "notes",
            "name": "Notes",
            "version": "1",
            "description": "x",
            "services": [{"name": "web", "image": "ghcr.io/acme/notes:2.1"}],
            "tests": [{"name": "web", "service": "web", "port": 8080, "path": "/"}],
            **({"first_start": first} if first is not None else {}),
        }
    )


def test_the_wait_follows_the_same_rule_as_the_model_services_first_start():
    w = app(adapter="notes")
    assert first_start.allowance(w, notes_adapter(download_gb=2.7)) == 1800 + 2700
    assert first_start.allowance(w, notes_adapter()) == first_start.OPEN_PATIENCE
    plain = notes_adapter()
    plain.first_start = None
    assert first_start.allowance(w, plain) is None
    # The model service: from its model table, as `model_service.start` waits.
    from opstend import model_service as ms

    inference = load_builtin()["inference"]
    small = inference.instantiate(
        "inference", "Inference", {"model": "qwen3-0.6b", "names": "192.0.2.5"},
        {"api_key": "k"},
    )  # fmt: skip
    seen = first_start.watch(small, inference)
    assert seen is not None and seen.reads_log and (seen.service, seen.port) == ("api", 9444)
    assert seen.allowed == ms.patience(ms.entry("qwen3-0.6b"))
    gateway = load_builtin()["inference-gateway"]
    both = gateway.instantiate(
        "gw", "AI gateway", {"names": "192.0.2.5"},
        {s.name: s.name for s in gateway.settings if s.type == "secret"},
    )  # fmt: skip
    long = first_start.watch(both, gateway)
    assert long is not None and not long.reads_log
    assert long.allowed == ms.patience(ms.entry("qwen3.5-4b", "inference-gateway"))
    assert first_start.watch(app(), load_builtin()["whoami"]) is None


class Slow(Updating):
    """A host on which the copy's port opens only after a few looks."""

    def __init__(self, log, name, opens_after=2):
        super().__init__(log, name)
        self.left = opens_after
        self.probes = 0

    async def run(self, argv, **kw):
        if argv[:2] == ["podman", "logs"]:
            return Result(argv, 0, "", "loading\n")
        if any(a.startswith("telnet://web:8080") for a in argv):
            self.probes += 1
            self.left -= 1
            return Result(argv, 0 if self.left < 0 else 7, "000", "")
        return await super().run(argv, **kw)


async def test_the_copy_waits_for_a_first_start_that_takes_long(monkeypatch):
    monkeypatch.setattr(first_start, "POLL", 0.0)
    log: list[str] = []
    slow = Slow(log, "a", opens_after=3)
    adapters = {"notes": notes_adapter(download_gb=1.0)}
    _log, _copied, said, store, ops = updating(
        monkeypatch, allowlisted(adapter="notes"), adapters, runner=slow
    )
    await ops.update("notes", {"web": NEW})
    assert store.get("workload", "notes")["services"][1]["image"] == NEW
    assert slow.probes == 4, "followed until the port opened"
    assert any(text.startswith("Waiting for Notes to answer on port 8080") for text in said)


async def test_a_copy_that_does_not_finish_its_first_start_changes_nothing(monkeypatch):
    monkeypatch.setattr(first_start, "POLL", 0.0)
    log: list[str] = []
    adapters = {"notes": notes_adapter(download_gb=1.0)}
    adapters["notes"].first_start.download_gb = None  # type: ignore[union-attr]
    slow = Slow(log, "a", opens_after=10**6)
    monkeypatch.setattr(first_start, "OPEN_PATIENCE", -1.0)
    _log, _copied, _said, store, ops = updating(
        monkeypatch, allowlisted(adapter="notes"), adapters, runner=slow
    )
    with pytest.raises(RuntimeError, match="did not finish its first start within"):
        await ops.update("notes", {"web": NEW})
    assert store.get("workload", "notes")["services"][1]["image"].endswith(":2.1")
    assert any(x.startswith("a: podman volume rm -f opstend-vfy-") for x in log)


async def test_the_model_services_copy_follows_its_download_and_its_failure(monkeypatch):
    monkeypatch.setattr(first_start, "POLL", 0.0)

    class Downloading(Updating):
        def __init__(self, log, name, logs):
            super().__init__(log, name)
            self.logs = list(logs)

        async def run(self, argv, **kw):
            if (
                argv[:2] == ["podman", "logs"]
                and "--tail" in argv
                and argv[2] == "--tail"
                and (argv[3] == "60")
            ):
                text = self.logs.pop(0) if len(self.logs) > 1 else self.logs[0]
                return Result(argv, 0, "", text)
            return await super().run(argv, **kw)

    # Older adapters have no trial mode and still need to copy and watch their downloads.
    inference = load_builtin()["inference"]
    service = inference.services[0]
    service.env = [env for env in service.env if env.name != "INFERENCE_TRIAL"]
    next(volume for volume in service.volumes if volume.name == "models").trial = None
    w = inference.instantiate(
        "inference", "Inference", {"model": "qwen3-0.6b", "names": "192.0.2.5"},
        {"api_key": "inference-api-key"},
    )  # fmt: skip
    w.state, w.host_id = "running", "linux:a"
    start = "downloading https://huggingface.co/x/Q.gguf (0.6 GB)\n"
    log: list[str] = []
    runner = Downloading(log, "a", [start, start + "  a.gguf: 0.3 of 0.6 GB\n",
                                    start + "serving qwen3-0.6b on port 9444\n"])  # fmt: skip
    _log, copied, said, store, ops = updating(
        monkeypatch, w, {"inference": inference}, runner=runner
    )
    store.put("secret", "inference-api-key",
              ops.vault.inside("inference-api-key", "k" * 48, label="key", owner="workload/x"))  # fmt: skip
    image = "ghcr.io/grethel-labs/inference:0.3.0"
    store.put("app_update", "inference", news("minor"))
    monkeypatch.setattr("opstend.workloads.updates.updated", lambda cur, imgs: _with(cur, image))

    async def unmoved(*_a):
        return []

    monkeypatch.setattr("opstend.workloads.updates.moved", unmoved)
    await ops.update("inference", {"api": image})
    assert any("0.3 of 0.6 GB" in text for text in said), said
    assert len([c for c in copied if c[0] == "opstend-inference-models"]) == 1
    failing = Downloading(
        log, "a", ["failed: <urlopen error [Errno -2] Name or service not known>\n"]
    )
    _log, _c, _s, store, ops = updating(monkeypatch, w, {"inference": inference}, runner=failing)
    store.put("secret", "inference-api-key",
              ops.vault.inside("inference-api-key", "k" * 48, label="key", owner="workload/x"))  # fmt: skip
    with pytest.raises(RuntimeError, match="did not start: <urlopen error"):
        await ops.update("inference", {"api": image})


def _with(current, image):
    target = current.model_copy(deep=True)
    target.services[0].image = image
    return target


# --- the copy of a cache keeps the host's room ----------------------------------------------


def test_a_copy_that_would_fill_the_disk_stops(tmp_path, monkeypatch):
    import io
    import tarfile

    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "model.gguf").write_bytes(os.urandom(10_000))
    stream = io.BytesIO()
    transfer.export(str(src), stream, [])
    data = stream.getvalue()
    assert tarfile.open(fileobj=io.BytesIO(data))
    done = transfer.receive(str(dst), io.BytesIO(data), [], chown=False, keep_free=True)
    assert done["bytes"] == 10_000
    monkeypatch.setattr(transfer, "KEEP_FREE_BYTES", 10**18)
    (dst / "model.gguf").unlink()
    with pytest.raises(ValueError, match="not enough free space"):
        transfer.receive(str(dst), io.BytesIO(data), [], chown=False, keep_free=True)
    # Without asking for it (backups, moves) nothing changes.
    assert transfer.receive(str(dst), io.BytesIO(data), [], chown=False)["bytes"] == 10_000


# --- installing: the same wait ------------------------------------------------------------


@pytest.fixture
def web():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def _finish(web, job):
    answer = web.post(f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]})
    assert answer.status_code == 200, answer.text
    for _ in range(300):
        done = web.get(f"/api/jobs/{job['id']}").json()["job"]
        if done["state"] in ("succeeded", "failed", "rolled_back"):
            return done
        asyncio.run(asyncio.sleep(0.02))
    raise AssertionError(done)


def test_a_plain_install_of_the_model_service_waits_for_its_first_start(web):
    ask = {
        "adapter": "inference",
        "id": "llm",
        "name": "Inference",
        "settings": {"model": "qwen3-0.6b", "names": "192.0.2.5"},
        "environment": "production",
    }
    job = web.post("/api/workloads", json=ask).json()
    assert "steps" in job, job
    assert [s["action"] for s in job["steps"]][:2] == ["workload.deploy", "workload.first_start"]
    assert job["steps"][0]["params"]["later"] is True
    wait = job["steps"][1]
    assert wait["params"]["size"] == "0.4 GB" and wait["params"]["patience"] > 1800
    assert (
        "has downloaded Qwen3 0.6B, Q4_K_M (0.4 GB)" in wait["effect"]
        and "the job shows how far" in wait["effect"]
    )
    assert _finish(web, job)["state"] == "succeeded"
    doc = web.rt.store.get("workload", "llm")
    assert doc["state"] == "running" and all(t["ok"] for t in doc["tests"])
    # An application whose first start is ordinary is checked at once, as before.
    plain = web.post(
        "/api/workloads",
        json={"adapter": "whoami", "id": "who", "name": "Who", "environment": "production"},
    ).json()
    assert [s["action"] for s in plain["steps"]] == ["workload.deploy"]
    assert "later" not in plain["steps"][0]["params"]


def test_the_wait_is_a_step_only_its_install_creates():
    assert "workload.first_start" in actions.OWN_ENDPOINT
    assert "workload.first_start" in actions.WITH_JOB and "workload.update" in actions.WITH_JOB
    from opstend.core.jobs import RESUMABLE

    assert "workload.first_start" in RESUMABLE


async def test_on_real_systems_the_install_follows_the_start_then_checks(monkeypatch):
    monkeypatch.setattr(first_start, "POLL", 0.0)
    store = Store()
    backend = actions.LiveBackend(store, {}, {}, {})
    log: list[str] = []
    slow = Slow(log, "a", opens_after=2)
    backend.linux = {"linux:a": type("M", (), {"runner": slow})()}  # type: ignore[assignment]
    told: list[str] = []

    async def progress(job_id, text):
        told.append(f"{job_id}: {text}")

    async def write(command):
        return store.apply(command)

    backend.progress, backend.write = progress, write
    monkeypatch.setattr(backend, "_adapters", lambda: {"notes": notes_adapter(download_gb=1.0)})
    w = app(adapter="notes", state="deploying")
    w.services = [w.services[1]]
    store.put("host", "linux:a", {"id": "linux:a", "address": "10.0.0.5"})
    store.put("workload", w.id, w.model_dump(mode="json"))
    result = await backend.call("workload.first_start", {"workload": "notes", "job": "j1"})
    assert result["seconds"] >= 0
    doc = store.get("workload", "notes")
    assert doc["state"] == "running" and all(t["ok"] for t in doc["tests"])
    assert any(t.startswith("j1: Waiting for Notes to answer on port 8080") for t in told)
    assert any(command.endswith(" ingress-probe") for command in log)
    assert await backend.verify("workload.first_start", {"workload": "notes"}, result)


def test_the_schema_offers_the_first_start():
    schema = json.loads(
        (Path(__file__).parents[1] / "docs/reference/adapter.schema.json").read_text()
    )
    assert "first_start" in schema["properties"]
    assert schema["$defs"]["FirstStart"]["properties"]["download_gb"]


async def test_the_application_starts_only_once_its_proxy_answers(monkeypatch):
    """Found in CI on a real host: squid prepares itself before it listens, and software
    that downloads at its start stopped, which a copy counts as not stable."""
    from opstend.workloads.backends import backend_for

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    asked: list[str] = []
    answers = iter([7, 7, 0])

    class Host:
        async def run(self, argv, **_):
            if argv[:2] == ["podman", "start"]:
                asked.append(f"start {argv[2]}")
            elif "telnet://egress:3128" in argv:
                asked.append(f"probe {argv[argv.index('--network') + 1]}")
                return Result(argv, next(answers), "", "")
            return Result(argv, 0, "", "")

    await backend_for().start_all(Host(), ["x-egress", "x-db", "x-web"], "opstend-wl-x")
    assert asked == ["start x-egress", *["probe opstend-wl-x"] * 3, "start x-db", "start x-web"]
    asked.clear()
    await backend_for().start_all(Host(), ["x-db", "x-web"], "opstend-wl-x")
    assert asked == ["start x-db", "start x-web"], "no proxy, nothing to wait for"


# --- a copy in the software's own trial mode (#408) -----------------------------------------


def engine_like(**changes):
    """An application whose adapter says how a copy runs: a switch for its trial mode and
    a cache a copy leaves empty (an AI engine: no model loaded, none downloaded)."""
    w = allowlisted(**changes)
    web = w.services[1]
    web.env = [
        EnvVar(name="NOTES_TRIAL", value="0", trial="1"),
        EnvVar(name="NOTES_MODE", value="full"),
    ]
    web.volumes[0].trial = "empty"
    return w


def test_a_sealed_copy_takes_the_trial_values_and_the_application_keeps_its_own():
    w = engine_like()
    copy = trial.seal(w.model_copy(deep=True), w.network)
    env = {e.name: e.value for e in copy.services[1].env}
    assert env == {"NOTES_TRIAL": "1", "NOTES_MODE": "full"}
    assert {e.name: e.value for e in w.services[1].env}["NOTES_TRIAL"] == "0"
    production = " ".join(" ".join(c.argv) for c in podman_plan(w, "127.0.0.1", []))
    assert "NOTES_TRIAL=0" in production and "NOTES_TRIAL=1" not in production


async def test_a_copy_in_trial_mode_gets_no_copy_of_a_cache_it_leaves_empty(monkeypatch):
    log, copied, _said, _store, ops = updating(monkeypatch, engine_like())
    await ops.update("notes", {"web": NEW})
    assert not [c for c in copied if c[0] == "opstend-notes-cache"], "no model copied"
    started = [x for x in log if "vfy-" in x and "NOTES_TRIAL" in x]
    assert started and all("NOTES_TRIAL=1" in x for x in started)


def test_the_trial_fields_are_left_out_when_unused_and_refused_for_a_secret():
    """Nodes of an earlier version read services strictly."""
    plain = allowlisted().services[1].model_dump(mode="json")
    assert "trial" not in plain["volumes"][0]
    assert "trial" not in EnvVar(name="A", value="1").model_dump(mode="json")
    with pytest.raises(ValueError):
        EnvVar(name="KEY", secret=True, trial="x")
    with pytest.raises(ValueError):
        VolumeSpec(name="cache", path="/cache", trial="full")
    with pytest.raises(ValueError):
        VolumeSpec(name="data", path="/data", trial="empty")  # backed up: never left empty


def test_an_engine_copy_in_trial_mode_is_seen_serving_and_waits_no_download():
    """Seen live on cn-0001 (2026-12-20): the copy of an engine update served without a
    model ("serving  on port 9444"), and OpsTend waited the download time of 36 GB."""
    from opstend import model_service as ms

    assert ms.read_log("serving  on port 9444\n").phase == "serving"
    assert ms.read_log("serving qwen4-35b-a3b on port 9444\n").phase == "serving"
    engine = load_builtin()["inference-engine-vulkan"]
    w = engine.instantiate(
        "qwen", "Qwen", {"model": "qwen4-35b-a3b", "names": "192.0.2.5"}, {"parallel": "k"}
    )
    assert first_start.allowance(w, engine) > 6 * 3600, "the model is downloaded at first"
    copy = trial.seal(w.model_copy(deep=True))
    assert first_start.allowance(copy, engine) == first_start.BASE_PATIENCE
