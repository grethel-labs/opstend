"""A sandbox that did not work keeps what shows why, and names the cause.

Regression (live test, Debian 13 with a 7.0 kernel): the copy of the vulnerability data
service died at start, but the job only quoted a line of the outbound proxy, the copy was
removed with its log, and self-management tried the same thing every ten minutes.
"""

from __future__ import annotations

import pytest

from opstend import i18n
from opstend.adapters.runner import Result
from opstend.builder import causes, trial
from opstend.builder.causes import Cause, Kind
from opstend.selfmanage import known_causes
from opstend.workloads.backends import UnitState
from opstend.workloads.backup_ops import explain
from opstend.workloads.catalog import load_builtin

TRACEBACK = """{"event": "starting", "port": 8444}
Traceback (most recent call last):
  File "/opt/advisories/bin/advisories", line 10, in <module>
    sys.exit(main())
  File "/usr/local/lib/python3.13/socket.py", line 663, in socketpair
    a, b = _socket.socketpair(family, type, proto)
PermissionError: [Errno 13] Permission denied
Exception ignored in: <function BaseEventLoop.__del__ at 0x7d47435dc180>
Traceback (most recent call last):
  File "/usr/local/lib/python3.13/asyncio/base_events.py", line 767, in __del__
    self.close()
AttributeError: '_UnixSelectorEventLoop' object has no attribute '_ssock'"""
SQUID_CLOSED = (
    "1797066975.965      0 10.89.11.18 NONE_NONE/000 0 - error:transaction-end-before-headers "
    "- HIER_NONE/- -"
)
SQUID_DENIED = (
    "1797066975.965      0 10.89.11.18 TCP_DENIED/403 3874 CONNECT mirror.example.org:443 "
    "- HIER_NONE/- text/html"
)


def workload():
    return load_builtin()["advisories"].instantiate(
        "upd-advisories", "Advisories", {}, {"api_key": "advisories-key"}
    )


class Scene:
    """A host whose containers are in given states (before and after the wait) and
    have given logs."""

    def __init__(self, before, after, logs) -> None:
        self.before, self.after, self.logs = before, after, logs
        self.inspected: set[str] = set()
        self.calls: list[list[str]] = []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.calls.append(argv)
        if argv[:2] == ["podman", "inspect"]:
            name = argv[-1].removeprefix("upd-advisories-")
            states = self.after if name in self.inspected else self.before
            self.inspected.add(name)
            return Result(argv, 0, states.get(name, "running|0|0|false") + "\n", "")
        if argv[:2] == ["podman", "logs"]:
            return Result(argv, 0, self.logs.get(argv[-1].removeprefix("upd-advisories-"), ""), "")
        if "--rm" in argv:  # a check from inside the network
            return Result(argv, 0, "000", "")
        return Result(argv, 0, "", "")


async def observed(before, after, logs) -> tuple[trial.Outcome, Scene]:
    scene = Scene(before, after, logs)
    outcome = await trial.observe(workload(), scene, ["secret-value"], settle=0)  # type: ignore[arg-type]
    return outcome, scene


async def test_a_stopped_container_keeps_its_log_and_its_exception_is_the_cause():
    long_log = "\n".join(f"line {i}" for i in range(300)) + "\n" + TRACEBACK
    outcome, scene = await observed(
        {}, {"server": "exited|1|1|false"}, {"server": long_log, "egress": SQUID_CLOSED}
    )
    assert not outcome.ok and outcome.failing == ["server"]
    # The last 200 lines of every container are asked for, not 60.
    assert all("200" in c for c in scene.calls if c[:2] == ["podman", "logs"])
    kept = trial.attachment(outcome)
    assert [c["service"] for c in kept["containers"]] == ["server"]
    server = kept["containers"][0]
    assert server["exit"] == 1 and server["restarts"] == 1 and server["oom"] is False
    assert "PermissionError" in server["log"] and server["memory_mb"] == 1024
    # socketpair() refused: the host's security rules, named as such.
    assert kept["cause"]["kind"] == "sockets_refused"
    assert kept["cause"]["line"] == "PermissionError: [Errno 13] Permission denied"
    # Not the proxy's line of a connection that the dying server left.
    said = explain(outcome)
    assert "may not open network sockets" in said
    assert "PermissionError: [Errno 13] Permission denied" in said
    assert "transaction-end" not in said


async def test_an_out_of_memory_kill_names_the_limit():
    outcome, _ = await observed({}, {"server": "exited|137|0|true"}, {"server": "loading\n"})
    cause = causes.classify(outcome)
    assert cause is not None and cause.kind == Kind.OUT_OF_MEMORY and cause.limit_mb == 1024
    assert "out of memory" in explain(outcome) and "1024 MB" in explain(outcome)
    assert trial.attachment(outcome)["containers"][0]["oom"] is True


@pytest.mark.parametrize("code, oom", [(3, False), (None, True), (None, None)])
async def test_a_guest_says_how_it_ended_and_not_what_it_does_not_know(monkeypatch, code, oom):
    """A guest of its own (a Proxmox container) is asked through its backend."""
    w = workload()
    name = w.container("server")

    class Guests:
        async def states(self, _runner, _names, **_):
            return {name: UnitState(False, "stopped", 0, exit_code=code, out_of_memory=oom)}

        async def log_tail(self, *_):
            return "the end"

    monkeypatch.setattr(trial, "_own_runtime", lambda _w: (Guests(), {name}))
    outcome = await trial.failed(w, Scene({}, {}, {}), [], "it stopped")  # type: ignore[arg-type]
    kept = next(c for c in trial.attachment(outcome)["containers"] if c["service"] == "server")
    assert kept.get("exit") == code and ("exit" in kept) == (code is not None)
    assert kept["oom"] is bool(oom)
    assert f"exit code {'not known' if code is None else code}" in trial.report(outcome)


async def test_a_restart_loop_counts_as_stopped():
    outcome, _ = await observed(
        {"server": "running|0|0|false"},
        {"server": "running|0|3|false"},
        {"server": "starting\nfatal: the configuration is invalid\nstarting"},
    )
    assert outcome.failing == ["server"]
    cause = causes.classify(outcome)
    assert cause == Cause(Kind.CRASH, "server", line="fatal: the configuration is invalid")


async def test_a_refused_host_is_named_with_the_proxy_log():
    outcome, _ = await observed(
        {},
        {"server": "exited|1|0|false"},
        {
            "server": "requests.exceptions.ProxyError: 403 Forbidden",
            "egress": f"{SQUID_CLOSED}\n{SQUID_DENIED}",
        },
    )
    cause = causes.classify(outcome)
    assert cause is not None and cause.kind == Kind.HOST_REFUSED
    assert cause.hosts == ["mirror.example.org"] and cause.service == "server"
    # The job says the cause, with the host's name, after the problem.
    assert explain(outcome) == f"{outcome.error} {cause.text()}."
    assert cause.text().startswith("The way out refused mirror.example.org, which server")
    kept = trial.attachment(outcome)
    assert {c["service"] for c in kept["containers"]} == {"server", "egress"}


async def test_a_refused_host_that_nothing_needed_is_not_blamed():
    outcome, _ = await observed(
        {},
        {"server": "exited|1|0|false"},
        {"server": "ValueError: bad setting", "egress": SQUID_DENIED},
    )
    cause = causes.classify(outcome)
    assert (
        cause is not None and cause.kind == Kind.CRASH and cause.line == "ValueError: bad setting"
    )


async def test_a_full_disk_is_named():
    outcome, _ = await observed(
        {},
        {"server": "exited|1|0|false"},
        {"server": "writing mirror\nOSError: [Errno 28] No space left on device: '/data/x'"},
    )
    cause = causes.classify(outcome)
    assert cause is not None and cause.kind == Kind.DISK_FULL and "No space left" in cause.line


@pytest.mark.parametrize(
    "log",
    [
        # whoami (Go) on Ubuntu 24.04, live test of #312.
        "2026/12/12 23:55:54 Starting up on port 80\n"
        "2026/12/12 23:55:54 listen tcp :80: socket: permission denied",
        # BusyBox.
        "nc: socket(AF_INET,1,0): Permission denied",
        # Java.
        "java.net.SocketException: Permission denied",
        # Python: asyncio's socketpair() at start (Debian 13 with a 7.0 kernel, #289).
        TRACEBACK,
    ],
)
async def test_a_service_that_may_not_open_sockets_is_named_so(log):
    outcome, _ = await observed({}, {"server": "exited|1|0|false"}, {"server": log})
    cause = causes.classify(outcome)
    assert cause is not None and cause.kind == Kind.SOCKETS_REFUSED and cause.service == "server"
    assert "ermission denied" in cause.line
    said = explain(outcome)
    assert "server may not open network sockets" in said and "AppArmor" in said
    assert cause.line in said


async def test_a_permission_error_that_is_not_about_sockets_is_a_crash():
    log = (
        "Traceback (most recent call last):\n"
        '  File "/app/main.py", line 3, in <module>\n'
        "    open('/data/config')\n"
        "PermissionError: [Errno 13] Permission denied: '/data/config'"
    )
    outcome, _ = await observed({}, {"server": "exited|1|0|false"}, {"server": log})
    cause = causes.classify(outcome)
    assert cause is not None and cause.kind == Kind.CRASH


@pytest.mark.parametrize("lang", ["de", "fr", "it", "es"])
@pytest.mark.parametrize(
    "cause",
    [
        Cause(Kind.OUT_OF_MEMORY, "server", limit_mb=1024),
        Cause(Kind.OUT_OF_MEMORY, "server"),
        Cause(Kind.DISK_FULL, "server", line="No space left on device"),
        Cause(Kind.HOST_REFUSED, "server", hosts=["mirror.example.org"]),
        Cause(Kind.CRASH, "server", line="PermissionError"),
        Cause(Kind.SOCKETS_REFUSED, "server", line="socket: permission denied"),
    ],
)
def test_every_cause_and_its_next_step_are_said_in_every_language(lang, cause):
    english = (str(cause.text()), str(cause.next_step()))
    token = i18n.current.set(lang)
    try:
        said = (str(cause.text()), str(cause.next_step()))
    finally:
        i18n.current.reset(token)
    assert said[0] != english[0] and said[1] != english[1]
    assert "server" in said[0]


class Store:
    def __init__(self, docs) -> None:
        self.docs = docs

    def get(self, kind, ident):
        return self.docs.get((kind, ident))


def stored(memory=1024, hosts=("storage.googleapis.com",), image="img:1", free=5):
    w = workload()
    w.host_id = "h1"
    w.services[0].memory_mb = memory
    w.services[0].image = image
    w.network.egress_hosts = list(hosts)
    host = {"capacity": {"disk_gb": 100}, "usage": {"disk_gb": 100 - free}}
    return Store({("workload", w.id): w.model_dump(mode="json"), ("host", "h1"): host}), w


@pytest.mark.parametrize(
    ("cause", "change"),
    [
        (Cause(Kind.OUT_OF_MEMORY, "server", limit_mb=1024), {"memory": 2048}),
        (Cause(Kind.DISK_FULL, "server", line="full"), {"free": 9}),
        (Cause(Kind.HOST_REFUSED, "server", hosts=["mirror.example.org"]),
         {"hosts": ("mirror.example.org",)}),
        (Cause(Kind.CRASH, "server", line="PermissionError"), {"image": "img:2"}),
    ],
)  # fmt: skip
def test_a_known_cause_holds_until_what_it_depends_on_changed(cause, change):
    store, w = stored()
    cause.inputs = known_causes.inputs(store, w)  # type: ignore[arg-type]
    assert known_causes.unchanged(cause, store)  # type: ignore[arg-type]
    # Less than a gigabyte freed is no change for a full disk.
    other, _ = stored(free=5)
    assert known_causes.unchanged(cause, other)  # type: ignore[arg-type]
    changed, _ = stored(**change)
    assert not known_causes.unchanged(cause, changed)  # type: ignore[arg-type]


def test_a_new_version_of_opstend_tries_again(monkeypatch):
    store, w = stored()
    cause = Cause(Kind.CRASH, "server", line="PermissionError")
    cause.inputs = known_causes.inputs(store, w)  # type: ignore[arg-type]
    monkeypatch.setattr(known_causes, "__version__", "99.0.0")
    assert not known_causes.unchanged(cause, store)  # type: ignore[arg-type]


async def test_self_management_does_not_try_again_while_the_cause_holds():
    """The automatic "Mirror Ubuntu" job failed nine times, once every ten minutes,
    for the same reason; the incident only said that the retry budget was used up."""
    from datetime import UTC, datetime, timedelta

    from opstend.core.audit import AuditLog
    from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, JobState, Step, StepFailed
    from opstend.core.policy import Category, Governor, Policy
    from opstend.core.store import Store as RealStore
    from opstend.selfmanage.proposal import Proposal
    from opstend.selfmanage.reconciler import Reconciler

    store = RealStore()
    w = workload()
    w.host_id = "h1"
    store.apply({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})
    tried: list[str] = []

    async def configure(params, ctx):
        tried.append(params["workload"])
        cause = Cause(Kind.CRASH, "server", line="PermissionError: [Errno 13] Permission denied")
        cause.inputs = known_causes.inputs(store, w)
        raise StepFailed(
            "did not work on a copy", {"trial": {"containers": [], "cause": cause.as_dict()}}
        )

    reg = ActionRegistry()
    reg.register(
        FunctionAction("workload.configure", "x", describe=lambda p: "x", execute=configure)
    )

    async def write(change):
        store.apply(change)

    engine = Engine(store, AuditLog(), reg, writer=write)
    rec = Reconciler(Governor(Policy()), engine)
    proposal = Proposal(
        Category.SYSTEM, f"workload/{w.id}", "Mirror Ubuntu", "a host runs Ubuntu",
        [Step(action="workload.configure", params={"workload": w.id})], key="ecosystems",
    )  # fmt: skip
    now = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
    [first] = await rec.act([proposal], now)
    job = await engine.run(first.job_id)
    assert job.state in (JobState.FAILED, JobState.ROLLED_BACK) and tried == [w.id]
    # The failed step keeps what the copy showed.
    assert job.steps[0].output["trial"]["cause"]["kind"] == "crash"
    # Ten minutes later: no new job; the incident names the cause and what helps.
    later = now + timedelta(minutes=10)
    [incident] = await rec.act([proposal], later)
    assert incident.state == "needs_operator" and incident.job_id == job.id
    assert "PermissionError" in incident.detail and "Read the log of server" in incident.detail
    assert len(engine.list()) == 1
    # A crash may come from the host, which OpsTend does not see change: a day later it
    # is tried once more.
    assert known_causes.unchanged(
        known_causes.last_cause(job), store, job.updated_at, job.updated_at + timedelta(hours=23)
    )
    assert not known_causes.unchanged(
        known_causes.last_cause(job), store, job.updated_at, job.updated_at + timedelta(days=1)
    )
    # Another image: the cause may be gone, so it is tried again.
    w.services[0].image = "ghcr.io/example/advisories:2"
    store.apply({"op": "put", "kind": "workload", "id": w.id, "data": w.model_dump(mode="json")})
    [again] = await rec.act([proposal], later + timedelta(minutes=10))
    assert again.job_id != job.id and len(engine.list()) == 2


POSTGRES = """2026-12-29 10:00:00 UTC LOG:  starting PostgreSQL 17.2
2026-12-29 10:00:00 UTC FATAL:  could not create lock file "/var/run/postgresql/.s.lock": Read-only file system
2026-12-29 10:00:00 UTC LOG:  database system is shut down
 stopped waiting
pg_ctl: could not start server
Examine the log output."""


def test_the_fatal_line_is_quoted_not_the_helper_that_gave_up():
    """#1048: PostgreSQL names the cause above the line of the helper that gave up."""
    assert "Read-only file system" in causes.telling_line(POSTGRES)
    later = POSTGRES + "\npsql: error: FATAL:  the database system is shutting down"
    assert "Read-only file system" in causes.telling_line(later)
