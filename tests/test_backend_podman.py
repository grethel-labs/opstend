"""The runtime interface for applications, and Podman as its backend: the same argument
lists the callers ran themselves before."""

import json

import pytest

from opstend.adapters.runner import Result
from opstend.workloads import manager, plan
from opstend.workloads.backends import Kind, UnitState, backend_for
from opstend.workloads.backends.podman import PROBE_IMAGE, PodmanBackend
from opstend.workloads.models import Workload


class Recorder:
    """A host that records every call and answers from a script (else 0, "", "")."""

    def __init__(self, answers=None):
        self.calls: list[tuple[list[str], dict]] = []
        self.answers = list(answers or [])

    async def run(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.answers:
            code, out, err = self.answers.pop(0)
            return Result(argv, code, out, err)
        return Result(argv, 0, "", "")

    @property
    def argvs(self):
        return [argv for argv, _ in self.calls]


def workload(**extra):
    return Workload.model_validate(
        {
            "id": "x",
            "name": "X",
            "state": "running",
            "host_id": "linux:a",
            "services": [
                {
                    "name": "web",
                    "image": "docker.io/library/nginx:1",
                    "ports": [{"container": 80, "exposure": "lan"}],
                    "volumes": [{"name": "data", "path": "/data"}],
                }
            ],
            "tests": [],
            **extra,
        }
    )


B = PodmanBackend()


def test_backend_for_is_podman():
    found = backend_for()
    assert found.name == "podman"
    assert found.kind == Kind.CONTAINER
    assert backend_for(workload()).name == "podman"


def test_create_plan_delegates():
    w = workload()
    made = B.create_plan(w, "192.0.2.10", [], None, True, "always")
    expected = plan.podman_plan(w, "192.0.2.10", [], None, True, "always")
    assert [c.argv for c in made] == [c.argv for c in expected]
    with_dns = B.create_plan(w, "192.0.2.10", [], start=False, dns=("10.0.0.53",))
    assert [c.argv for c in with_dns] == [
        c.argv for c in plan.podman_plan(w, "192.0.2.10", [], start=False, dns=("10.0.0.53",))
    ]
    assert [c.argv for c in B.removal_plan(w, True)] == [c.argv for c in plan.removal_plan(w, True)]
    assert B.units(w) == plan.container_names(w)


STATES_FORMAT = (
    "{{.Name}}\t{{.State.Running}}\t{{.State.Status}}\t{{.RestartCount}}"
    "\t{{json .NetworkSettings.Networks}}"
    "\t{{if .Config.Healthcheck}}{{.Config.Healthcheck.Interval}}{{end}}"
    "\t{{.State.StartedAt}}"
    "\t{{.State.ExitCode}}\t{{.State.OOMKilled}}"
    "\topstend-recovered"
)


async def test_states_parses_all_fields():
    line = '/opstend-x-web\ttrue\trunning\t2\t{"opstend-x":{"IPAddress":"10.89.0.5"}}\t'
    host = Recorder([(0, line + "\n", "")])
    found = await B.states(host, ["opstend-x-web"])
    assert found == {"opstend-x-web": UnitState(True, "running", 2, {"opstend-x": "10.89.0.5"})}
    assert host.calls == [
        (
            ["podman", "inspect", "--format", STATES_FORMAT, "opstend-x-web"],
            {"check": False, "timeout": 30},
        )
    ]


async def test_states_reads_the_health_interval():
    host = Recorder([(0, "x-in-80\tfalse\texited\t0\tnull\t0s\n", "")])
    found = await B.states(host, ["x-in-80"])
    assert found["x-in-80"] == UnitState(False, "exited", 0, {}, "0s")


@pytest.mark.parametrize(
    "status, code, oom, said",
    [
        ("exited", "7", "false", (7, False)),
        ("exited", "137", "true", (137, True)),
        ("running", "0", "false", (None, None)),
        ("created", "0", "false", (None, None)),  # it never ran
    ],
)
async def test_states_says_how_a_unit_ended(status, code, oom, said):
    line = f"x-web\tfalse\t{status}\t0\t{{}}\t\t2026-01-01 00:00:00 +0000 UTC\t{code}\t{oom}\n"
    found = await B.states(Recorder([(0, line, "")]), ["x-web"])
    assert (found["x-web"].exit_code, found["x-web"].out_of_memory) == said


async def test_states_partial():
    line = "x-web\ttrue\trunning\t0\t{}\t"
    host = Recorder([(125, line, "Error: no such object: x-db")])
    found = await B.states(host, ["x-db", "x-web"])
    assert list(found) == ["x-web"]
    assert found["x-web"].running


async def test_stop_argv():
    host = Recorder()
    await B.stop(host, ["a"], grace=30, timeout=90)
    await B.stop(host, ["a", "b"], timeout=300, check=True)
    assert host.calls == [
        (["podman", "stop", "--time", "30", "a"], {"check": False, "timeout": 90}),
        (["podman", "stop", "--time", "30", "a", "b"], {"check": True, "timeout": 300}),
    ]


async def test_forwarders_are_not_waited_for_as_long_as_the_application():
    """Seen live: the public entry kept its connections open, and the forwarder was waited
    for 30 seconds with the port closed, at every move."""
    host = Recorder()
    await B.stop(host, ["x-web", "x-in-80", "x-in-api"], grace=600)
    await B.stop(host, ["x-in-80"], grace=1)
    await B.restart(host, ["x-web", "x-in-80"])
    assert [argv for argv in host.argvs if argv[0] == "podman"] == [
        ["podman", "stop", "--time", "5", "x-in-80"],
        ["podman", "stop", "--time", "600", "x-web", "x-in-api"],
        ["podman", "stop", "--time", "1", "x-in-80"],
        ["podman", "restart", "--time", "30", "x-web"],
        ["podman", "restart", "--time", "5", "x-in-80"],
    ]


async def test_a_restart_that_fails_leaves_the_forwarders():
    """The caller makes everything again where a container is gone."""
    host = Recorder([(0, "", "")] * 2 + [(125, "", "no such container")])
    done = await B.restart(host, ["x-web", "x-in-80"], check=False)
    assert done.code == 125
    assert host.argvs[-1] == ["podman", "restart", "--time", "30", "x-web"]


async def test_start_all_proxy_first():
    host = Recorder()
    await B.start_all(host, ["x-web", "x-egress"], "net")
    assert host.argvs == [
        [plan.OPSTEND, "volume-owner"],  # data a cut-off plan closed for x-web first
        ["podman", "start", "x-egress"],
        ["podman", "run", "--rm", "--network", "net", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", PROBE_IMAGE,
         "-sS", "--max-time", "5", "-o", "/dev/null", "telnet://egress:3128"],
        ["podman", "start", "x-web"],
    ]  # fmt: skip
    assert json.loads(host.calls[0][1]["input_data"])["container"] == "x-web"
    assert host.calls[1][1] == {"check": True, "timeout": 300}


async def test_probe_tcp_argv():
    host = Recorder()
    await B.probe_tcp(host, "net", "db", 5432)
    await B.probe_tcp(host, "net", "db", 5432, image="img", write_out="%{http_code}")
    assert host.calls == [
        (
            ["podman", "run", "--rm", "--network", "net", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", PROBE_IMAGE,
             "-sS", "--max-time", "5", "-o", "/dev/null", "telnet://db:5432"],
            {"check": False, "timeout": 60},
        ),
        (
            ["podman", "run", "--rm", "--network", "net", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", "img",
             "-sS", "--max-time", "5", "-o", "/dev/null", "-w", "%{http_code}",
             "telnet://db:5432"],
            {"check": False, "timeout": 60},
        ),
    ]  # fmt: skip


async def test_probe_http_argv():
    host = Recorder()
    await B.probe_http(host, "net", "http://web:80/")
    assert host.calls == [
        (
            ["podman", "run", "--rm", "--network", "net", "--cap-drop=ALL",
         "--security-opt=no-new-privileges", "--userns=auto", PROBE_IMAGE,
             "-sS", "--max-time", "10", "-w", "\n%{http_code}", "http://web:80/"],
            {"check": False, "timeout": 60},
        )
    ]  # fmt: skip


async def test_listed_none_on_failure():
    argv = [
        "podman",
        "ps",
        "--all",
        "--format",
        "{{.Names}}",
        "--filter",
        "label=opstend.workload=x",
    ]
    host = Recorder([(1, "", "boom"), (0, "x-web\nx-db\n", "")])
    assert await B.listed(host, "x") is None
    assert await B.listed(host, "x") == ["x-web", "x-db"]
    assert host.calls == [(argv, {"check": False, "timeout": 60})] * 2


def test_console_argv():
    assert B.console_argv("x-web", None) == [
        "podman",
        "exec",
        "-it",
        "--env",
        "TERM=xterm-256color",
        "x-web",
        "sh",
        "-c",
        "command -v bash >/dev/null 2>&1 && exec bash -l || exec sh -l",
    ]
    assert B.console_argv("x-web", "ls") == ["podman", "exec", "x-web", "sh", "-c", "ls"]


async def test_secrets():
    host = Recorder([(0, "", ""), (1, "", "")])
    assert await B.secret_exists(host, "s")
    assert not await B.secret_exists(host, "s")
    await B.discard_secret(host, "s")
    assert host.calls == [
        (["podman", "secret", "inspect", "--format", "{{.ID}}", "s"], {"check": False}),
        (["podman", "secret", "inspect", "--format", "{{.ID}}", "s"], {"check": False}),
        (["podman", "secret", "rm", "s"], {"check": False}),
    ]


async def test_discard_force():
    host = Recorder()
    await B.discard(host, ["n"], force=True)
    await B.discard(host, ["n", "m"], timeout=300)
    assert host.calls == [
        (["podman", "rm", "-f", "--ignore", "n"], {"check": False}),
        (["podman", "rm", "n", "m"], {"check": False, "timeout": 300}),
    ]


async def test_exists_and_volume_exists():
    host = Recorder([(0, "", ""), (1, "", ""), (0, "", "")])
    assert await B.exists(host, "n")
    assert not await B.exists(host, "n")
    assert await B.volume_exists(host, "v")
    assert host.calls == [
        (["podman", "container", "exists", "n"], {"check": False, "timeout": 60}),
        (["podman", "container", "exists", "n"], {"check": False, "timeout": 60}),
        (["podman", "volume", "exists", "v"], {"check": False}),
    ]


async def test_lifecycle_argv():
    host = Recorder([(0, "", "")] * 5 + [(125, "", "")])
    await B.restart(host, ["a", "b"])
    await B.restart(host, ["a"], check=False)
    assert await B.set_restart_policy(host, "a", "no") == 125
    settled = [
        json.loads(kw["input_data"]) for argv, kw in host.calls if argv[-1] == "volume-owner"
    ]
    assert [(x["action"], x["container"]) for x in settled] == [
        ("settle", "a"),
        ("settle", "b"),
        ("settle", "a"),
    ]  # before each restart, what waits for the containers is given to them
    assert [c for c in host.calls if c[0][-1] != "volume-owner"] == [
        (["podman", "restart", "--time", "30", "a", "b"], {"check": True, "timeout": 300}),
        (["podman", "restart", "--time", "30", "a"], {"check": False, "timeout": 300}),
        (["podman", "update", "--restart=no", "a"], {"check": False, "timeout": 60}),
    ]


async def test_restart_policy_lets_a_refusal_through():
    class Refusing(Recorder):
        async def run(self, argv, **kw):
            raise PermissionError("not allowed")

    with pytest.raises(PermissionError):
        await B.set_restart_policy(Refusing(), "a", "no")


async def test_image_digest_and_local_digests():
    digest = "sha256:" + "a" * 64
    host = Recorder(
        [
            (0, digest + "\n", ""),
            (125, "", "no such container"),
            (0, f"docker.io/library/nginx@{digest}\nlocalhost/x:1\n", ""),
        ]
    )
    assert await B.image_digest(host, "x-web") == digest
    assert await B.image_digest(host, "x-gone") == ""
    assert await B.local_digests(host, "nginx:1") == [digest]
    assert host.calls == [
        (["podman", "inspect", "--format", "{{.ImageDigest}}", "x-web"],
         {"check": False, "timeout": 60}),
        (["podman", "inspect", "--format", "{{.ImageDigest}}", "x-gone"],
         {"check": False, "timeout": 60}),
        (["podman", "image", "inspect", "--format", "{{range .RepoDigests}}{{println .}}{{end}}",
          "nginx:1"], {"check": False, "timeout": 60}),
    ]  # fmt: skip


async def test_id_map():
    host = Recorder([(0, json.dumps({"UidMap": ["0:100000:65536"]}), "")])
    assert await B.id_map(host, "x-web") == ["0:100000:65536"]
    assert host.calls == [
        (["podman", "inspect", "--format", "{{json .HostConfig.IDMappings}}", "x-web"], {})
    ]
    bad = Recorder([(0, json.dumps({"UidMap": ["nonsense"]}), "")])
    with pytest.raises(ValueError):
        await B.id_map(bad, "x-web")


async def test_log_tail():
    host = Recorder([(0, "out", "err")])
    assert await B.log_tail(host, "x-web") == "out\nerr"
    assert host.calls == [
        (["podman", "logs", "--tail", "60", "x-web"], {"check": False, "timeout": 30})
    ]


async def test_health_checks():
    log = [{"ExitCode": 0, "Output": "old"}, {"ExitCode": 3, "Output": "said"}]
    host = Recorder(
        [
            (0, "", ""),
            (0, json.dumps({"Status": "x", "Log": log}), ""),
            (0, "0s\n", ""),
            (125, "", "gone"),
            (0, "", ""),
        ]
    )
    await B.run_check(host, "x-web", timeout=60)
    assert await B.last_check(host, "x-web") == (3, "said")
    assert await B.check_interval(host, "x-in") == "0s"
    assert await B.check_interval(host, "x-in") is None
    await B.fetch_probe(host)
    assert host.calls == [
        (["podman", "healthcheck", "run", "x-web"], {"check": False, "timeout": 60}),
        (["podman", "inspect", "--format", "{{json .State.Health}}", "x-web"],
         {"check": False, "timeout": 30}),
        (["podman", "container", "inspect", "--format", "{{.Config.Healthcheck.Interval}}",
          "x-in"], {"check": False, "timeout": 30}),
        (["podman", "container", "inspect", "--format", "{{.Config.Healthcheck.Interval}}",
          "x-in"], {"check": False, "timeout": 30}),
        (["podman", "pull", "--quiet", PROBE_IMAGE], {"check": False, "timeout": 600}),
    ]  # fmt: skip


async def test_execute_and_remove_delegate(monkeypatch):
    seen = []

    async def execute(plan_, runner, vault, log=None, *, host_name=""):
        seen.append(("execute", plan_, host_name))
        return [["podman", "x"]]

    async def remove(w, runner, purge):
        seen.append(("remove", w.id, purge))

    monkeypatch.setattr(manager, "execute", execute)
    monkeypatch.setattr(manager, "remove", remove)
    assert await B.execute([], Recorder(), None, host_name="a") == [["podman", "x"]]  # type: ignore[arg-type]
    await B.remove(workload(), Recorder(), True)
    assert seen == [("execute", [], "a"), ("remove", "x", True)]


def test_one_off_args_delegates():
    w = workload()
    service = w.services[0]
    assert B.one_off_args(w, service, ["ls"], "x-action-1") == plan.one_off_args(
        w, service, ["ls"], "x-action-1"
    )


def test_probe_image_unchanged():
    assert PROBE_IMAGE == "docker.io/curlimages/curl:8.16.0"
    assert manager.PROBE_IMAGE is PROBE_IMAGE


async def test_states_reads_when_this_run_began_beside_the_health_interval():
    line = "x-in-80\ttrue\trunning\t0\tnull\t30s\t2026-12-29 10:00:00.5 +0000 UTC\n"
    found = await B.states(Recorder([(0, line, "")]), ["x-in-80"])
    assert found["x-in-80"].health_every == "30s"
    assert found["x-in-80"].started == "2026-12-29 10:00:00.5 +0000 UTC"


@pytest.mark.parametrize(("said", "is_proxy"), [("service=", True), ("service=egress", False)])
async def test_the_outbound_proxy_is_not_waited_for_but_a_service_of_that_name_is(said, is_proxy):
    """Measured: the first process of the proxy's image does not pass the signal on, so every
    stop waited its whole time."""

    class Told(Recorder):
        async def run(self, argv, **kw):
            done = await super().run(argv, **kw)
            return Result(argv, 0, said, "") if argv[1] == "inspect" else done

    host = Told()
    names = ["x-egress", "x-web", "x-in-80"]
    await B.stop(host, names)
    await B.restart(host, names, "net")
    ran = [" ".join(argv[1:]) for argv in host.argvs if argv[1] in ("stop", "restart", "run")]
    ran = ["asked" if line.startswith("run") else line for line in ran]
    if is_proxy:
        assert ran == [
            "stop --time 5 x-in-80",
            "stop --time 30 x-web",
            "stop --time 0 x-egress",
            # The application may ask for its way out as soon as it starts.
            "restart --time 0 x-egress",
            "asked",
            "restart --time 30 x-web",
            "restart --time 5 x-in-80",
        ]
    else:
        assert ran == [
            "stop --time 5 x-in-80",
            "stop --time 30 x-egress x-web",
            "restart --time 30 x-egress x-web",
            "restart --time 5 x-in-80",
        ]


async def test_a_proxy_made_anew_alone_does_not_wait_for_the_one_there_is(monkeypatch):
    steps = []

    async def execute(plan_, *_args, **_kw):
        steps.extend(" ".join(c.argv[:4]) for c in plan_)

    backend = PodmanBackend()
    monkeypatch.setattr(backend, "execute", execute)
    host = Recorder([(0, "10.89.0.2", "")])
    await backend.replace_egress_proxy(host, workload(), None)
    at = steps.index("podman stop --time 0")
    assert steps[at + 1].startswith("podman run")
