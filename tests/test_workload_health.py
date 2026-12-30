"""Self-healing needs real observations: applications are checked on every node."""

import json

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.cluster.consensus import Role
from opstend.config import Config
from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import Host, Platform, Resources
from opstend.runtime import Runtime
from opstend.selfmanage import workloads as health
from opstend.selfmanage.health import ProbeResult
from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import WorkloadState


def whoami():
    w = load_builtin()["whoami"].instantiate("who", "Who", {}, {})
    w.host_id, w.state = "linux:a", WorkloadState.RUNNING
    return w


class Podman(Runner):
    def __init__(self, w, running=True, restarts=0, missing=()):
        super().__init__()
        self.w, self.running, self.restarts, self.missing = w, running, restarts, set(missing)
        self.calls = []

    async def run(self, argv, **kw):
        from opstend.workloads.plan import container_names

        self.calls.append(argv)
        if argv[:2] == ["podman", "inspect"]:
            lines = [
                f"{n}\t{str(self.running).lower()}\t{'running' if self.running else 'exited'}"
                + f"\t{self.restarts}\t"
                + json.dumps({self.w.network_name: {"IPAddress": "10.89.0.2"}})
                + "\t"
                for n in container_names(self.w)
                if n not in self.missing
            ]
            return Result(argv, 0, "\n".join(lines), "")
        if argv[:2] == ["podman", "restart"] and self.missing:
            return Result(argv, 125, "", "no such container")
        return Result(argv, 0, "\n200", "")


async def ok(_address, _port, _test):
    return ""


async def silent(_address, _port, _test):
    return "TimeoutError"


async def test_each_way_an_application_can_fail():
    w = whoami()
    for runner, probe, expected, text in (
        (Podman(w), ok, "healthy", ""),
        (Podman(w, running=False), ok, "unhealthy", "Not running"),
        (Podman(w, missing=["who-web"]), ok, "unhealthy", "Missing"),
        (Podman(w), silent, "unhealthy", "does not answer"),
    ):
        found, _ = await health.check(w, runner, {}, probe)
        assert found.result == expected and text in found.detail, (expected, found)
    _, counts = await health.check(w, Podman(w, restarts=2), {}, ok)
    found, _ = await health.check(w, Podman(w, restarts=5), counts, ok)
    assert found.result == "unhealthy" and "restarting" in found.detail.lower()


def test_one_miss_warns_three_are_critical_and_the_window_is_bounded():
    w = whoami()
    bad = health.Check(ProbeResult.UNHEALTHY, "x")
    doc = None
    healths = []
    for found in [bad, bad, bad] + [health.Check(ProbeResult.HEALTHY)] * 7:
        doc = health.record(w, found, doc).model_dump(mode="json")
        healths.append(doc["health"])
    assert healths[:4] == ["warning", "warning", "critical", "ok"]
    assert doc["checks"] == ["healthy"] * 5, "a stable application stops changing"


async def test_real_checks_lead_to_a_restart_job(monkeypatch):
    """Regression (found in the lab): outside the demo nothing was ever checked."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for kind in ("service", "workload", "finding", "update", "node", "publication"):
        rt.store.replace_kind(kind, {})
    w = whoami()
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    host = Host(
        id="linux:a", name="a", platform=Platform.LINUX, address="10.0.0.2", capacity=Resources()
    )
    rt.store.put("host", host.id, host.model_dump(mode="json"))
    podman = Podman(w, running=False)

    class Machine:
        runner = podman

    rt.machines = {"linux:a": Machine()}
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])

    async def write(entry):
        if entry["op"] == "put":
            rt.store.put(entry["kind"], entry["id"], entry["data"])
        else:
            rt.store.delete(entry["kind"], entry["id"])

    monkeypatch.setattr(rt, "write", write)
    for _ in range(3):
        await rt._watch_workloads()
    service = rt.store.get("service", "wl-who")
    assert service["health"] == "critical" and service["checks"] == ["unhealthy"] * 3
    fleet = rt.fleet()
    from opstend.selfmanage.reconciler import Observations

    obs = Observations(
        services=fleet.services(),
        probes={s.id: [ProbeResult(c) for c in s.checks] for s in fleet.services()},
    )
    proposals = rt.reconciler.propose(obs)
    assert [(p.target, p.steps[0].action) for p in proposals] == [
        ("service/wl-who", "service.restart")
    ]
    # While a job works on it nothing is checked and nothing alarms, and what its
    # restarts said stays. Seen live: applying network rules forgot it.
    rt.store.put("service", "wl-who", {**service, "restarts": 4})
    w.state = WorkloadState.DEPLOYING
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    await rt._watch_workloads()
    busy = rt.store.get("service", "wl-who")
    assert busy["restarts"] == 4 and busy["health"] == "maintenance" and not busy["checks"]
    # Stopping the application on purpose ends the watching: no alarm.
    w.state = WorkloadState.STOPPED
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    await rt._watch_workloads()
    assert rt.store.get("service", "wl-who") is None


async def test_repair_restarts_or_deploys_again_when_containers_are_gone(monkeypatch):
    from opstend import actions
    from opstend.core.store import Store
    from opstend.workloads import manager

    async def checks(wl, runner, *a, **kw):
        return [{"ok": True}]

    monkeypatch.setattr(manager, "smoke_tests", checks)
    w = whoami()
    for missing, redeployed in (((), False), (("who-web",), True)):
        store = Store()
        store.put("workload", w.id, w.model_dump(mode="json"))
        host = Host(
            id="linux:a",
            name="a",
            platform=Platform.LINUX,
            address="10.0.0.2",
            capacity=Resources(),
        )
        store.put("host", host.id, host.model_dump(mode="json"))
        service = health.record(w, health.Check(ProbeResult.UNHEALTHY, "x"), None).model_dump(
            mode="json"
        )
        store.put("service", service["id"], service)
        podman = Podman(w, missing=missing)
        machine = type("M", (), {"runner": podman})()
        backend = actions.LiveBackend(store, {}, {}, {"linux:a": machine})

        async def write(entry, store=store):
            store.put(entry["kind"], entry["id"], entry["data"])

        backend.write = write
        result = await backend.call("service.restart", {"service": service["id"]})
        assert result == {"redeployed": redeployed}
        ran = [" ".join(argv) for argv in podman.calls]
        assert any(c.startswith("podman restart --time 30 who-web") for c in ran)
        assert any(c.startswith("podman run") for c in ran) is redeployed
        assert store.get("service", "wl-who")["checks"] == []


async def test_repair_never_starts_an_application_with_empty_data(monkeypatch):
    """Regression: containers and volumes gone (a rebuilt host) led to a redeploy with
    new, empty volumes - healthy to look at, and backed up over the good backups.
    """
    from opstend import actions
    from opstend.core.store import Store

    w = load_builtin()["uptime-kuma"].instantiate("mon", "Monitor", {}, {})
    w.host_id, w.state = "linux:a", WorkloadState.RUNNING
    store = Store()
    store.put("workload", w.id, w.model_dump(mode="json"))
    store.put("host", "linux:a", Host(id="linux:a", name="a", platform=Platform.LINUX,
                                      address="10.0.0.2", capacity=Resources()))  # fmt: skip
    service = health.record(w, health.Check(ProbeResult.UNHEALTHY, "x"), None).model_dump(
        mode="json"
    )
    store.put("service", service["id"], service)

    class Wiped(Podman):
        async def run(self, argv, **kw):
            if argv[:3] == ["podman", "volume", "exists"]:
                self.calls.append(argv)
                return Result(argv, 1, "", "")
            return await super().run(argv, **kw)

    podman = Wiped(w, missing=["mon-kuma"])
    machine = type("M", (), {"runner": podman})()
    backend = actions.LiveBackend(store, {}, {}, {"linux:a": machine})
    with pytest.raises(RuntimeError, match="Restore it from a backup"):
        await backend.call("service.restart", {"service": service["id"]})
    ran = [" ".join(argv) for argv in podman.calls]
    assert not any(c.startswith(("podman run", "podman volume create")) for c in ran)


@pytest.mark.parametrize(
    ("podman", "dns", "installed"),
    [
        (False, False, ["podman", "aardvark-dns"]),
        (True, False, ["aardvark-dns"]),  # hosts prepared before this was fixed
        (True, True, []),
    ],
)
def test_a_prepared_host_can_resolve_container_names(monkeypatch, podman, dns, installed):
    """Regression (found in the lab): on a fresh Debian only podman itself was installed,
    so an application could not find its own database.
    """
    from opstend.workloads import hostprep

    ran = []
    monkeypatch.setattr(
        hostprep.shutil,
        "which",
        lambda name: (
            f"/usr/bin/{name}" if name == "apt-get" or (name == "podman" and podman) else None
        ),
    )
    monkeypatch.setattr(hostprep, "has_container_dns", lambda: dns)
    monkeypatch.setattr(hostprep, "_run", ran.append)
    hostprep.ensure_podman()
    if not installed:
        assert ran == []
    else:
        assert ran[-1] == ["apt-get", "install", "-y", "--no-install-recommends", *installed]


class OldPodman(Podman):
    """Podman of a given version whose forwarders have the given health check interval."""

    def __init__(self, w, version, interval):
        super().__init__(w)
        self.version, self.interval = version, interval

    async def run(self, argv, **kw):
        from opstend.workloads import ingress
        from opstend.workloads.plan import container_names

        self.calls.append(argv)
        forwarders = {
            ingress.container_name(self.w.id, p.container) for _, p in ingress.ports(self.w)
        }
        if argv == ["podman", "--version"]:
            return Result(argv, 0, f"podman version {self.version}\n", "")
        if argv[:2] == ["podman", "inspect"]:
            lines = [
                f"{n}\ttrue\trunning\t0\t"
                + json.dumps({self.w.network_name: {"IPAddress": "10.89.0.2"}})
                + f"\t{self.interval if n in forwarders else ''}"
                for n in container_names(self.w)
            ]
            return Result(argv, 0, "\n".join(lines), "")
        if argv[:3] == ["podman", "container", "inspect"]:
            return Result(argv, 0, f"{self.interval}\n", "")
        if argv[:2] == ["podman", "run"]:
            self.interval = "1m0s"
        return Result(argv, 0, "", "")


def forwarder_of(w):
    from opstend.workloads import ingress

    (found,) = [ingress.container_name(w.id, p.container) for _, p in ingress.ports(w)]
    return found


@pytest.mark.parametrize(
    ("version", "flagged"), [("5.2.5", True), ("5.4.2", False), ("4.9.3", True)]
)
async def test_forwarders_podman_cannot_update_get_a_job_in_the_maintenance_window(
    monkeypatch, version, flagged
):
    """A forwarder made before it had a health check interval shows "starting" for good.
    Podman 5.3 and newer change that at the agent's start; older Podman cannot, so the
    forwarder is made anew - by a job in the maintenance window, not silently."""
    from datetime import UTC, datetime, time

    from opstend.core.policy import Category, Governor, Policy, Verdict
    from opstend.core.windows import DAYS, Window
    from opstend.selfmanage.reconciler import Observations

    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for kind in ("service", "workload", "finding", "update", "node", "publication"):
        rt.store.replace_kind(kind, {})
    w = whoami()
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    rt.machines = {"linux:a": type("M", (), {"runner": OldPodman(w, version, "0s")})()}
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])

    async def write(entry):
        rt.store.put(entry["kind"], entry["id"], entry["data"])

    monkeypatch.setattr(rt, "write", write)
    await rt._watch_workloads()
    name = forwarder_of(w)
    service = rt.store.get("service", "wl-who")
    assert service["unchecked_forwarders"] == ([name] if flagged else [])
    proposals = [
        p
        for p in rt.reconciler.propose(Observations(services=rt.fleet().services()))
        if p.key == "forwarders:who"
    ]
    if not flagged:
        assert not proposals, "Podman 5.3 or newer: the agent changes it in place"
        return
    (p,) = proposals
    assert p.category == Category.MAINTENANCE and p.target == "workload/who"
    assert [(s.action, s.params) for s in p.steps] == [
        ("workload.forwarders", {"workload": "who", "names": [name]})
    ]
    later = datetime.now(UTC).hour
    closed = Window(
        days=list(DAYS), start=time((later + 6) % 24, 0), duration_minutes=60, timezone="UTC"
    )
    verdict = Governor(Policy(window=closed)).decide(p.category, p.target).verdict
    assert verdict == Verdict.WAIT_WINDOW, "runs on its own, but in the maintenance window"


async def test_the_forwarder_job_makes_them_anew_with_a_health_check_and_checks_the_port():
    from opstend import actions
    from opstend.core.store import Store

    w = whoami()
    name = forwarder_of(w)
    for interval, made in (("0s", True), ("1m0s", False)):
        store = Store()
        store.put("workload", w.id, w.model_dump(mode="json"))
        host = Host(
            id="linux:a", name="a", platform=Platform.LINUX, address="10.0.0.2",
            capacity=Resources(),
        )  # fmt: skip
        store.put("host", host.id, host.model_dump(mode="json"))
        flagged = health.record(w, health.Check(ProbeResult.HEALTHY, unchecked=[name]), None)
        store.put("service", flagged.id, flagged.model_dump(mode="json"))
        podman = OldPodman(w, "5.2.5", interval)
        backend = actions.LiveBackend(
            store, {}, {}, {"linux:a": type("M", (), {"runner": podman})()}
        )

        async def write(entry, store=store):
            store.put(entry["kind"], entry["id"], entry["data"])

        backend.write = write
        result = await backend.call("workload.forwarders", {"workload": "who", "names": [name]})
        assert result == {"recreated": [name] if made else []}
        runs = [argv for argv in podman.calls if argv[:2] == ["podman", "run"]]
        if made:
            (run,) = runs
            assert "--replace" in run and name in run and "--health-interval=60s" in run
            assert any("ingress-probe" in " ".join(argv) for argv in podman.calls)
        else:
            assert not runs, "already checked: nothing to do"
        # Regression (lab): the flag stayed until the next check, and a second job followed.
        assert store.get("service", "wl-who")["unchecked_forwarders"] == []


def test_the_maintenance_category_waits_for_the_window_and_runs_by_itself():
    from opstend.core.policy import DISRUPTIVE, PRESETS, Autonomy, Category, Policy

    assert Category.MAINTENANCE in DISRUPTIVE
    assert Policy().autonomy[Category.MAINTENANCE] == Autonomy.AUTO
    assert PRESETS["careful"][Category.MAINTENANCE] == Autonomy.PROPOSE
    # A policy stored before the category existed follows self-healing (restarts).
    stored = Policy(autonomy={"restart": "propose", "patch": "auto"})
    assert stored.autonomy[Category.MAINTENANCE] == Autonomy.PROPOSE


async def test_the_forwarders_of_a_container_of_proxmox_are_asked_of_podman():
    """Seen live: "Missing containers: ldb-in-5432", and a restart every ten minutes."""
    w = whoami()
    w.runtime = "proxmox-lxc"

    class Host(Runner):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "inspect"]:
                asked = [a for a in argv[4:]]
                assert all("-in-" in n for n in asked), "the guest is not Podman's"
                lines = [f"{n}\ttrue\trunning\t0\t{{}}\t" for n in asked]
                return Result(argv, 0, "\n".join(lines), "")
            units = json.loads(kw["input_data"])["names"]
            found = [{"unit": n, "status": "running", "address": "10.0.0.9"} for n in units]
            return Result(argv, 0, json.dumps({"units": found}), "")

    found = await health.containers(w, Host())
    from opstend.workloads.plan import container_names

    assert set(found) == set(container_names(w)) and all(c.running for c in found.values())


def watched_on_a(monkeypatch, w, running=True):
    """A runtime whose own machine holds `w`."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for kind in ("service", "workload", "finding", "update", "node", "publication"):
        rt.store.replace_kind(kind, {})
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    podman = Podman(w, running=running)

    class Machine:
        runner = podman

    rt.machines = {"linux:a": Machine()}
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])

    async def write(entry):
        if entry["op"] == "put":
            rt.store.put(entry["kind"], entry["id"], entry["data"])
        else:
            rt.store.delete(entry["kind"], entry["id"])

    monkeypatch.setattr(rt, "write", write)
    return rt


@pytest.mark.parametrize("state", health.WATCHED)
async def test_an_application_in_each_watched_state_is_checked(monkeypatch, state):
    # A sandbox rests in "testing": it was skipped as if a job were working on it (#1222).
    w = whoami()
    w.state = state
    rt = watched_on_a(monkeypatch, w, running=False)
    await rt._watch_workloads()
    assert rt.store.get("service", "wl-who")["checks"] == ["unhealthy"]


@pytest.mark.parametrize("job_state", [JobState.RUNNING, JobState.VERIFYING])
async def test_a_sandbox_a_job_works_on_is_not_checked(monkeypatch, job_state):
    # Taking a sandbox into operation stops it while its state stays "testing".
    w = whoami()
    w.state = WorkloadState.TESTING
    rt = watched_on_a(monkeypatch, w, running=False)
    await rt._watch_workloads()
    assert rt.store.get("service", "wl-who")
    takeover = Job(
        title="Take Who into operation",
        category="deploy",
        target="workload/who-prod",
        state=job_state,
        steps=[
            Step(action="workload.deploy", params={"workload": "who-prod", "from_sandbox": "who"}),
            Step(action="workload.remove", params={"workload": "who", "purge": True}),
        ],
    )
    monkeypatch.setattr(rt.engine, "list", lambda **_: [takeover])
    await rt._watch_workloads()
    # No alarm and nothing for a repair to act on.
    assert rt.store.get("service", "wl-who") is None


async def test_a_sandbox_with_a_job_that_only_waits_is_checked(monkeypatch):
    w = whoami()
    w.state = WorkloadState.TESTING
    rt = watched_on_a(monkeypatch, w)
    waiting = Job(
        title="Remove expired sandbox Who",
        category="sandbox",
        target="workload/who",
        state=JobState.AWAITING_APPROVAL,
        steps=[Step(action="workload.remove", params={"workload": "who", "purge": True})],
    )
    monkeypatch.setattr(rt.engine, "list", lambda **_: [waiting])
    await rt._watch_workloads()
    assert rt.store.get("service", "wl-who")["checks"]


class Recovered(Podman):
    """An agent that started a crashed container again says so in the last column."""

    def __init__(self, w, said):
        super().__init__(w)
        self.said = said

    async def run(self, argv, **kw):
        done = await super().run(argv, **kw)
        if argv[:2] != ["podman", "inspect"]:
            return done
        first = self.w.container(self.w.services[0].name) + "\t"  # the forwarder never crashed
        lines = []
        for line in done.stdout.split("\n"):
            said = self.said if line.startswith(first) else ""
            lines.append(f"{line}\t2026-12-30 03:00:00\t0\tfalse\t{said}")
        return Result(argv, 0, "\n".join(lines), "")


async def test_a_crash_the_agent_made_good_is_still_told():
    w = whoami()
    name = w.container(w.services[0].name)
    calm, counts = await health.check(w, Recovered(w, ""), {}, ok)
    assert calm.result == "healthy" and not calm.recovered
    once, counts = await health.check(w, Recovered(w, "1,137,1000,0"), counts, ok)
    assert once.result == "unhealthy" and once.recovered == {name: (137, 1000)}
    assert once.detail == f"{name} ended with exit code 137 and was started again."
    after, counts = await health.check(w, Recovered(w, "1,137,1000,0"), counts, ok)
    assert after.result == "healthy"
    # A program that keeps crashing is not healthy although the round sees it running.
    looping, _ = await health.check(w, Recovered(w, "3,1,1200,1"), counts, ok)
    again, _ = await health.check(w, Recovered(w, "3,1,1200,1"), {name: 3}, ok)
    for found in (looping, again):
        assert found.result == "unhealthy" and "restarting" in found.detail.lower()


async def test_an_agent_that_says_nothing_is_no_error():
    """An agent of an earlier version leaves the column as it was asked."""
    w = whoami()
    found, _ = await health.check(w, Recovered(w, "opstend-recovered"), {}, ok)
    assert found.result == "healthy" and not found.recovered


async def test_each_crash_made_good_is_written_down_once_by_the_leading_node(monkeypatch):
    """The audit log is each node's own: only the leading node's is the one people read, so
    a crash on another node reaches it with the service's entry."""
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    for kind in ("service", "workload"):
        rt.store.replace_kind(kind, {})
    w = whoami()
    rt.store.put("workload", w.id, w.model_dump(mode="json"))
    podman = Recovered(w, "1,137,1000,0")

    class Machine:
        runner = podman

    rt.machines = {"linux:a": Machine()}
    monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:a"])
    meta = {}
    monkeypatch.setattr(rt.store, "meta", meta.get)
    monkeypatch.setattr(rt.raft, "role", Role.LEADER)

    async def write(entry):
        if entry["op"] == "put":
            rt.store.put(entry["kind"], entry["id"], entry["data"])
        elif entry["op"] == "meta":
            meta[entry["key"]] = entry["value"]

    monkeypatch.setattr(rt, "write", write)
    said = []
    monkeypatch.setattr(rt.audit, "record", lambda *a, **kw: said.append((a, kw)))
    for _ in range(3):
        await rt._watch_workloads()
    name = w.container(w.services[0].name)
    assert said == [
        (
            ("opstend", "workload.restarted_after_crash", "workload/who"),
            {"detail": {"container": name, "exit_code": 137}},
        )
    ]
    podman.said = "2,1,2000,0"
    await rt._watch_workloads()
    assert len(said) == 2
    # Another node's entry, which only arrived in the store.
    monkeypatch.setattr(rt, "own_hosts", list)
    other = rt.store.get("service", "wl-who")
    other["recovered"] = {"container": name, "exit_code": 2, "at": 3000}
    rt.store.put("service", "wl-who", other)
    await rt._watch_workloads()
    assert said[-1][1] == {"detail": {"container": name, "exit_code": 2}}
