"""A person's stop holds: through a restart of the machine, and in what OpsTend reports.

Regression (found in the lab): an application stopped in OpsTend was reported as stopped
while containers of it ran. Its outbound proxy and its entry containers had never been
stopped, and every container keeps `--restart=always`, which podman-restart.service
starts at boot even after a stop by hand.
"""

import json
import time

import pytest

from opstend import actions
from opstend.adapters.runner import Result, Runner
from opstend.config import Config
from opstend.core.jobs import Step
from opstend.core.models import Host, Platform, Resources
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.selfmanage.reconciler import Observations
from opstend.workloads.backends.proxmox_lxc import ProxmoxLxcBackend
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Egress, WorkloadState
from opstend.workloads.plan import container_names, podman_plan


def app():
    """An application with an outbound proxy, its service and an entry container."""
    w = load_builtin()["whoami"].instantiate("who", "Who", {}, {})
    w.network.egress, w.network.egress_hosts = Egress.ALLOWLIST, ["example.org"]
    w.host_id, w.state = "linux:a", WorkloadState.RUNNING
    return w


class Container:
    def __init__(self, policy):
        self.running, self.policy = True, policy


def _value(argv, option):
    for i, arg in enumerate(argv):
        if arg.startswith(f"{option}="):
            return arg.split("=", 1)[1]
        if arg == option:
            return argv[i + 1]
    return None


class Podman(Runner):
    """Containers as Podman keeps them. `updates_restart`: Podman 5.1 and later can
    change a container's restart policy; before, only creating it again can."""

    def __init__(self, w, updates_restart=True, agent_refuses=False):
        super().__init__()
        self.w, self.updates_restart, self.agent_refuses = w, updates_restart, agent_refuses
        self.containers = {n: Container("always") for n in container_names(w)}
        self.calls = []

    def reboot(self):
        """The machine starts again: podman-restart.service runs
        `podman start --all --filter restart-policy=always`, which also starts containers
        a person stopped by hand (Podman 5.4, tried)."""
        for c in self.containers.values():
            c.running = c.policy == "always"

    def up(self):
        return {n for n, c in self.containers.items() if c.running}

    async def run(self, argv, **kw):
        self.calls.append(argv)
        cmd, args = argv[1] if len(argv) > 1 else "", argv[2:]
        names = [a for a in args if a in self.containers]
        if argv[0] != "podman":
            return Result(argv, 0, "", "")
        if cmd == "inspect" and "opstend.service" in " ".join(argv):  # asked of the proxy only
            return Result(argv, 0, "service=\n", "")
        if cmd == "stop":
            for n in names:
                self.containers[n].running = False
        elif cmd in ("start", "restart"):
            for n in names:
                self.containers[n].running = True
        elif cmd == "update":
            if self.agent_refuses:  # the agent of a host not updated yet
                raise PermissionError("podman update is not allowed through the agent")
            if not self.updates_restart:
                return Result(argv, 125, "", "Error: unknown flag: --restart")
            for n in names:
                self.containers[n].policy = _value(args, "--restart")
        elif cmd in ("run", "create") and "--name" in args:
            name = _value(args, "--name")
            c = self.containers.setdefault(name, Container("always"))
            c.policy, c.running = _value(args, "--restart") or "no", cmd == "run"
        elif cmd == "inspect":
            lines = [
                f"{n}\t{str(c.running).lower()}\t{'running' if c.running else 'exited'}\t0\t"
                + json.dumps({self.w.network_name: {"IPAddress": "10.89.0.2"}})
                + "\t"
                for n, c in self.containers.items()
                if n in names
            ]
            return Result(argv, 0, "\n".join(lines), "")
        return Result(argv, 0, "", "")


def backend_with(w, podman):
    store = Store()
    store.put("workload", w.id, w.model_dump(mode="json"))
    store.put("host", "linux:a", Host(id="linux:a", name="a", platform=Platform.LINUX,
                                      address="10.0.0.2", capacity=Resources()).model_dump())  # fmt: skip
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": type("M", (), {"runner": podman})()})

    async def write(entry):
        store.put(entry["kind"], entry["id"], entry["data"])

    backend.write = write
    return backend, store


async def power(backend, action):
    await backend.call("workload.power", {"workload": "who", "action": action})


async def test_a_stop_stops_every_container_and_survives_a_reboot():
    w = app()
    podman = Podman(w)
    backend, store = backend_with(w, podman)
    assert len(podman.containers) == 3, "outbound proxy, service, entry"
    await power(backend, "stop")
    assert podman.up() == set(), "the outbound proxy and the entry stop as well"
    assert {c.policy for c in podman.containers.values()} == {"no"}
    doc = store.get("workload", "who")
    assert doc["state"] == "stopped" and doc["keep_stopped"] is True
    podman.reboot()
    assert podman.up() == set(), "the machine started again; the application stays stopped"
    await power(backend, "start")
    assert podman.up() == set(podman.containers)
    assert {c.policy for c in podman.containers.values()} == {"always"}
    doc = store.get("workload", "who")
    assert doc["state"] == "running" and doc["keep_stopped"] is False
    podman.reboot()
    assert podman.up() == set(podman.containers), "running again after the next reboot"


async def test_before_podman_5_1_the_stopped_containers_are_created_again():
    """Podman before 5.1 (Ubuntu 24.04, Debian 12) cannot change a restart policy: the
    containers are created again, without starting, and with `always` when started."""
    w = app()
    podman = Podman(w, updates_restart=False)
    backend, _store = backend_with(w, podman)
    await power(backend, "stop")
    assert podman.up() == set()
    assert {c.policy for c in podman.containers.values()} == {"no"}
    podman.reboot()
    assert podman.up() == set()
    await power(backend, "start")
    assert podman.up() == set(podman.containers)
    assert {c.policy for c in podman.containers.values()} == {"always"}
    podman.reboot()
    assert podman.up() == set(podman.containers)


async def test_an_agent_that_refuses_podman_update_gets_the_containers_created_again():
    """Found on a test machine: the agent of a host that is not updated yet refuses
    `podman update`; the stop must hold all the same, and not fail half-way."""
    w = app()
    podman = Podman(w, agent_refuses=True)
    backend, store = backend_with(w, podman)
    await power(backend, "stop")
    assert store.get("workload", "who")["state"] == "stopped"
    podman.reboot()
    assert podman.up() == set()
    await power(backend, "start")
    podman.reboot()
    assert podman.up() == set(podman.containers)


async def test_a_restart_of_a_stopped_application_keeps_it_running_after_a_reboot():
    w = app()
    podman = Podman(w)
    backend, store = backend_with(w, podman)
    await power(backend, "stop")
    await power(backend, "restart")
    assert store.get("workload", "who")["keep_stopped"] is False
    podman.reboot()
    assert podman.up() == set(podman.containers)


def test_nothing_else_starts_the_containers():
    """`podman auto-update` restarts only containers labelled for it; OpsTend's are not."""
    w = app()
    plan = podman_plan(w, "10.0.0.2", [])
    assert not any("io.containers.autoupdate" in " ".join(c.argv) for c in plan)
    stopped = podman_plan(w, "10.0.0.2", [], start=False, restart="no")
    created = [c.argv for c in stopped if c.argv[:2] == ["podman", "create"]]
    assert len(created) == 3 and all("--restart=no" in a for a in created)
    assert not any(c.argv[:2] == ["podman", "run"] and "--detach" in c.argv for c in stopped)


def runtime_with(w, podman, monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for kind in ("service", "workload", "finding", "update", "node", "publication"):
        rt.store.replace_kind(kind, {})
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    rt.machines = {"linux:a": type("M", (), {"runner": podman})()}
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])

    async def write(entry):
        if entry["op"] == "put":
            rt.store.put(entry["kind"], entry["id"], entry["data"])
        else:
            rt.store.delete(entry["kind"], entry["id"])

    monkeypatch.setattr(rt, "write", write)
    return rt


async def test_the_watch_records_a_stopped_application_that_runs(monkeypatch):
    w = app()
    w.state, w.keep_stopped = WorkloadState.STOPPED, True
    podman = Podman(w)  # started outside OpsTend, or by Podman before this fix
    rt = runtime_with(w, podman, monkeypatch)
    await rt._watch_workloads()
    doc = rt.store.get("workload", "who")
    assert doc["state"] == "running"
    assert "started outside OpsTend or by a restart of its machine" in doc["message"]
    assert doc["keep_stopped"] is True, "what the person asked for is not forgotten"
    assert podman.up() == set(podman.containers), "nothing is stopped behind anyone's back"


async def test_the_watch_leaves_a_stopped_application_that_is_down(monkeypatch):
    w = app()
    w.state = WorkloadState.STOPPED
    podman = Podman(w)
    podman.containers["who-web"].running = False  # the proxy alone is not the application
    rt = runtime_with(w, podman, monkeypatch)
    await rt._watch_workloads()
    assert rt.store.get("workload", "who")["state"] == "stopped"
    assert rt.store.get("service", "wl-who") is None


def proposals(rt, doc):
    obs = Observations(workloads=[doc], names={doc["id"]: doc["name"]})
    return [p for p in rt.reconciler.propose(obs) if p.category == Category.POWER]


def test_a_system_service_that_runs_against_a_stop_is_offered_to_stop_again():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    w = app()
    w.keep_stopped = True
    doc = w.model_dump(mode="json")
    assert proposals(rt, doc) == [], "an ordinary application: only the truth is recorded"
    doc["definition"] = {**(doc.get("definition") or {}), "provides": ["vulnerability-data"]}
    found = proposals(rt, doc)
    assert len(found) == 1 and found[0].ask, "a person approves; never silently"
    assert found[0].steps == [
        Step(action="workload.power", params={"workload": "who", "action": "stop"})
    ]
    assert proposals(rt, {**doc, "keep_stopped": False}) == []
    assert proposals(rt, {**doc, "state": "stopped"}) == []


async def test_the_watch_leaves_an_application_a_running_job_works_on(monkeypatch):
    """A host update stores its applications as stopped before it stops their
    containers: that moment is not a stop that failed."""
    from opstend.core.jobs import Job, JobState

    w = app()
    w.state = WorkloadState.STOPPED
    podman = Podman(w)
    rt = runtime_with(w, podman, monkeypatch)
    job = Job(
        id="upd",
        title="Update a",
        category=Category.PATCH,
        target="linux:a",
        state=JobState.RUNNING,
        steps=[
            Step(action="host.update_apps_stop", params={"host": "linux:a", "workloads": ["who"]})
        ],
    )
    rt.store.put("job", job.id, job.model_dump(mode="json"))
    await rt._watch_workloads()
    assert rt.store.get("workload", "who")["state"] == "stopped"


def test_a_node_of_an_earlier_version_reads_the_record():
    """During a rolling update a node without `keep_stopped` reads the record: it ignores
    the field, and what it writes back reads as not kept stopped (no job is offered)."""
    from pydantic import create_model

    from opstend.core.models import Localized
    from opstend.workloads.models import Workload

    fields = {
        name: (info.annotation, info)
        for name, info in Workload.model_fields.items()
        if name != "keep_stopped"
    }
    Earlier = create_model("Earlier", __base__=Localized, **fields)
    w = app()
    w.state, w.keep_stopped = WorkloadState.STOPPED, True
    doc = w.model_dump(mode="json")
    assert doc["keep_stopped"] is True
    old = Earlier.model_validate(doc)
    assert old.state == "stopped" and not hasattr(old, "keep_stopped")
    back = Workload.model_validate(old.model_dump(mode="json"))
    assert back.keep_stopped is False


class OpenBaoDown:
    """The vault while OpenBao cannot be reached: every value it holds is out of reach."""

    def __init__(self, store):
        self.store = store
        self.read = []

    def reveal(self, secret_id):
        from opstend import openbao

        self.read.append(secret_id)
        raise openbao.Unavailable("OpenBao cannot be reached (ConnectError)")


async def test_a_stopped_application_whose_secrets_are_in_openbao_stays_stopped_without_it():
    """The two together: an application whose secret lives in OpenBao, on a Podman before
    5.1, where a stop creates the containers again. Its secret is already on the host, so
    the stop and the next start never need OpenBao, which may be down meanwhile."""
    w = app()
    w.secrets = {"PASSWORD": "who-password"}
    podman = Podman(w, updates_restart=False)
    backend, store = backend_with(w, podman)
    store.put("secret", "who-password", {"id": "who-password", "owner": "workload/who",
                                         "held": "openbao", "path": "apps/who/who-password"})  # fmt: skip
    backend.vault = OpenBaoDown(store)
    await power(backend, "stop")
    assert store.get("workload", "who")["state"] == "stopped"
    podman.reboot()
    assert podman.up() == set(), "stays stopped through a restart of the machine"
    await power(backend, "start")
    assert podman.up() == set(podman.containers)
    podman.reboot()
    assert podman.up() == set(podman.containers)
    assert backend.vault.read == [], "no value was read: OpenBao was not needed"
    created = [c for c in podman.calls if c[:3] == ["podman", "secret", "create"]]
    assert not [c for c in created if "opstend-who-password" in c], "the secret stays as it was"


def test_the_preview_of_a_start_says_who_stopped_it_and_why():
    """Seen live: an engine stopped for a test was started while the test had its memory."""
    from fastapi.testclient import TestClient

    from opstend.api.app import build_app

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]

        def ask(action, **more):
            made = client.post("/api/workloads/kuma/actions", json={"action": action, **more})
            assert made.status_code == 200, made.text
            return made.json()

        def carry_out(job):
            done = client.post(
                f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
            )
            assert done.status_code == 200, done.text
            for _ in range(200):
                state = client.get(f"/api/jobs/{job['id']}").json()["job"]["state"]
                if state in ("succeeded", "failed"):
                    break
                time.sleep(0.02)
            assert state == "succeeded"

        plain = ask("restart")
        assert "stopped it" not in plain["steps"][0]["effect"]
        stop = ask("stop", reason="GPU test until 20:00.")
        assert stop["reason"] == "GPU test until 20:00."
        carry_out(stop)
        start = ask("start")
        said = start["steps"][0]["effect"]
        assert f"(job {stop['id']}): GPU test until 20:00. Ask before you start it" in said
        assert start["title"] == "Start Uptime Kuma", "the list of jobs keeps a short title"
        carry_out(start)  # a warning, not a refusal
        carry_out(ask("stop"))
        assert "without giving a reason" in ask("start")["steps"][0]["effect"]


@pytest.mark.parametrize("state", [WorkloadState.RUNNING, WorkloadState.STOPPED])
async def test_the_watch_looks_after_the_secret_files_of_containers(monkeypatch, state):
    w = app()
    w.runtime, w.state = "proxmox-lxc", state
    rt = runtime_with(w, Podman(w), monkeypatch)
    looked: list[str] = []

    async def mend_secrets(self, workload, runner, vault):
        looked.append(workload.id)
        return []

    monkeypatch.setattr(ProxmoxLxcBackend, "mend_secrets", mend_secrets)
    await rt._watch_workloads()
    await rt._watch_workloads()
    assert looked == ["who"], "at once, and then not in every round"
