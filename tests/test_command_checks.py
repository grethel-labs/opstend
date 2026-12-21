"""Checks that run a command in a service's container: for software without a port."""

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from opstend import agent_rules
from opstend.adapters.runner import CommandError, Result, Runner
from opstend.api.app import build_app
from opstend.builder.draft import check
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.selfmanage import workloads as health
from opstend.workloads import manager
from opstend.workloads.catalog import Adapter, SmokeTest
from opstend.workloads.models import WorkloadState
from opstend.workloads.plan import one_off_args, service_args

PORTLESS = """\
id: tool
name: Tool
version: "1.0.0"
description: Waits for commands.
services:
  - name: panel
    image: ghcr.io/acme/tool:1.2
    command: [tool, idle]
resources: {cpus: 0.25, memory_mb: 128, storage_gb: 1}
network: {egress: none}
tests:
  - {name: The tool answers, service: panel, command: [tool, ready]}
"""


def checked(text: str):
    return check(f"Draft.\n```yaml\n{text}```", "", set(), "tool", "https://github.com/acme/tool")


# --- the format ---------------------------------------------------------------------


def test_a_check_has_a_port_or_a_command_never_both_or_neither():
    assert SmokeTest(name="a", service="s", command=["x", "ready"]).port is None
    assert SmokeTest(name="a", service="s", port=80).command is None
    for wrong in (
        {"name": "a", "service": "s"},
        {"name": "a", "service": "s", "port": 80, "command": ["x"]},
        {"name": "a", "service": "s", "command": []},
        {"name": "a", "service": "s", "command": [str(i) for i in range(9)]},
        {"name": "a", "service": "s", "command": ["x"], "path": "/health"},
        {"name": "a", "service": "s", "command": ["x"], "expect_status": [204]},
    ):
        with pytest.raises(ValidationError):
            SmokeTest.model_validate(wrong)


def test_a_port_check_is_written_as_before():
    """Nodes of an earlier version read adapters strictly: no new key unless it is used."""
    written = SmokeTest(name="a", service="s", port=80).model_dump()
    assert "command" not in written and written["port"] == 80
    written = SmokeTest(name="a", service="s", command=["x"]).model_dump()
    assert "port" not in written and written["command"] == ["x"]
    adapter = Adapter.model_validate(yaml.safe_load(PORTLESS))
    again = Adapter.model_validate(adapter.model_dump(mode="json"))
    assert again.tests == adapter.tests


# --- drafts -------------------------------------------------------------------------


def test_a_portless_draft_with_a_command_check_is_accepted():
    draft = checked(PORTLESS)
    assert draft.usable, draft.problems
    assert draft.adapter.tests[0].command == ["tool", "ready"]


@pytest.mark.parametrize(
    ("old", "new", "complaint"),
    [
        ("command: [tool, ready]", 'command: [tool, "a\\nb"]', "each part is one short line"),
        ("command: [tool, ready]", f"command: [tool, {'x' * 301}]", "each part is one short line"),
        ("command: [tool, ready]", 'command: [tool, "a\\tb"]', "each part is one short line"),
        ("service: panel, command", "service: nothing, command", "unknown service"),
        ("command: [tool, ready]", "command: []", "adapter format"),
        ("command: [tool, ready]", "command: [tool, ready], port: 80", "adapter format"),
    ],
)
def test_bad_command_checks_are_refused(old, new, complaint):
    assert old in PORTLESS
    draft = checked(PORTLESS.replace(old, new, 1))
    assert any(complaint in p for p in draft.problems), draft.problems


def test_a_service_has_at_most_one_check_command():
    twice = PORTLESS + "  - {name: Again, service: panel, command: [tool, version]}\n"
    draft = checked(twice)
    assert any("at most one check with a command" in p for p in draft.problems), draft.problems


def test_a_draft_still_needs_a_check():
    draft = checked(PORTLESS.split("tests:")[0])
    assert any("at least one test" in p for p in draft.problems), draft.problems


# --- running it ---------------------------------------------------------------------


def workload(command=("tool", "ready"), expect_text=None):
    adapter = Adapter.model_validate(yaml.safe_load(PORTLESS))
    adapter.tests[0].command = list(command)
    adapter.tests[0].expect_text = expect_text
    w = adapter.instantiate("tl", "Tool", {}, {})
    w.host_id, w.state = "linux:a", WorkloadState.RUNNING
    return w


class Podman(Runner):
    """A host with the tool's container: its health check (the check command) ends with
    `code`, prints `output`; `podman` answers `answer` (1: unhealthy, 125: no check)."""

    def __init__(self, w, code=0, output="", answer=None, hang=False):
        super().__init__()
        self.w, self.code, self.output, self.hang = w, code, output, hang
        self.answer = (0 if code == 0 else 1) if answer is None else answer
        self.calls = []

    async def run(self, argv, **kw):
        self.calls.append((argv, kw))
        name = self.w.container("panel")
        if argv[:3] == ["podman", "healthcheck", "run"]:
            if self.hang:
                raise CommandError(argv, -1, "timed out")
            said = "healthy" if self.answer == 0 else "unhealthy"
            return Result(argv, self.answer, said if self.answer < 2 else "", "no such container")
        if argv == ["podman", "inspect", "--format", "{{json .State.Health}}", name]:
            log = [{"ExitCode": 0, "Output": "old"}, {"ExitCode": self.code, "Output": self.output}]
            return Result(argv, 0, json.dumps({"Status": "x", "Log": log}), "")
        if argv[:2] == ["podman", "inspect"]:  # the ongoing health check's look at containers
            return Result(argv, 0, f"{name}\ttrue\trunning\t0\t{{}}\t", "")
        raise AssertionError(argv)


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(manager, "PAUSE", 0)


def test_the_check_command_is_fixed_in_the_container_and_left_out_of_one_offs():
    w = workload()
    args = service_args(w, w.services[0], "127.0.0.1", [], False)
    at = args.index("--health-cmd")
    assert json.loads(args[at + 1]) == ["tool", "ready"]
    assert "--health-interval=disable" in args and "--health-timeout=30s" in args
    assert args[-2:] == ["tool", "idle"], "the service's own command stays"
    once = one_off_args(w, w.services[0], ["tool", "status"], "tl-action-1")
    assert not any("health" in a or "ready" in a for a in once), once
    # Through the agent: Podman runs only what the container was made with.
    agent_rules.check("podman", args[1:])
    agent_rules.check("podman", ["healthcheck", "run", w.container("panel")])
    agent_rules.check("podman", ["inspect", "--format", "{{json .State.Health}}", "tl-panel"])
    plain = workload()
    plain.tests = [{"name": "x", "service": "panel", "port": 80, "path": "/"}]
    assert "--health-cmd" not in service_args(plain, plain.services[0], "127.0.0.1", [], False)


async def test_a_command_check_runs_in_the_service_s_container(quick):
    w = workload()
    runner = Podman(w, output="ready: config loaded\n")
    [result] = await manager.smoke_tests(w, runner, hidden=[])
    argv, kw = runner.calls[0]
    assert argv == ["podman", "healthcheck", "run", w.container("panel")]
    assert kw["timeout"] > manager.CHECK_SECONDS == 30
    assert result["ok"] and result["detail"] == "ready: config loaded"
    assert result["command"] == ["tool", "ready"], "the definition stays next to the result"


async def test_a_command_check_fails_on_its_exit_code_a_missing_text_or_a_timeout(quick):
    for code, output, text, hang, answer, said in (
        (1, "no config", None, False, None, "Exit code 1: no config"),
        (0, "starting", "ready", False, None, "the expected text is missing: starting"),
        (0, "", None, True, None, "longer than 30 s"),
        (0, "", None, False, 125, "could not run the check: no such container"),
    ):
        w = workload(expect_text=text)
        runner = Podman(w, code=code, output=output, hang=hang, answer=answer)
        [result] = await manager.smoke_tests(w, runner, hidden=[])
        assert not result["ok"] and said in result["detail"], (said, result)
        runs = [a for a, _ in runner.calls if a[:2] == ["podman", "healthcheck"]]
        assert len(runs) == manager.ATTEMPTS, "it is tried again, as a port is"
    w = workload(expect_text="ready")
    [result] = await manager.smoke_tests(w, Podman(w, output="all ready"), hidden=[])
    assert result["ok"]


async def test_what_a_command_check_says_is_short_and_never_a_secret(quick):
    w = workload()
    said = "token=hunter2-very-secret " + "x" * 400
    runner = Podman(w, code=1, output=said)
    [result] = await manager.smoke_tests(w, runner, hidden=["hunter2-very-secret"])
    assert "hunter2" not in result["detail"] and "[secret]" in result["detail"]
    assert len(result["detail"]) <= 160
    # Without knowing the secrets, nothing of its output is kept: only how it ended.
    [result] = await manager.smoke_tests(w, Podman(w, code=3, output=said))
    assert result["detail"] == "Exit code 3"


async def test_secrets_come_from_the_vault_when_one_is_given(quick):
    w = workload()
    w.secrets = {"TOKEN": "sec-1"}

    class Vault:
        def reveal(self, secret_id):
            assert secret_id == "sec-1"
            return "hunter2-very-secret"

    runner = Podman(w, code=1, output="token=hunter2-very-secret")
    [result] = await manager.smoke_tests(w, runner, vault=Vault())
    assert result["detail"] == "Exit code 1: token=[secret]"


async def test_the_ongoing_health_check_runs_the_command_too():
    w = workload()

    async def never(*_):
        raise AssertionError("a command check has no port to probe")

    found, _ = await health.check(w, Podman(w), {}, never)
    assert found.result == "healthy", found
    found, _ = await health.check(w, Podman(w, code=2, output="token=x"), {}, never)
    assert found.result == "unhealthy" and "panel" in found.detail, found
    assert "Exit code 2" in found.detail
    assert "token" not in found.detail, "no output: the health entry is shown to viewers"


# --- an adapter a project publishes ---------------------------------------------------


VENDORED = Path(__file__).parent / "data" / "vendored"


def test_the_directory_panel_with_a_command_check_can_be_written_in():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as web:
        web.headers["x-csrf-token"] = web.get(
            "/api/session", headers={"accept-language": "en"}
        ).json()["csrf"]
        text = (VENDORED / "directory-panel-adapter.yaml").read_text()
        assert "\ntests:" not in text
        text = text.replace(
            "\nactions:",
            "\ntests:\n  - name: The panel answers\n    service: panel\n"
            "    command: [directory-panel, ready]\n\nactions:",
            1,
        )
        found = web.post("/api/catalog/import", json={"adapter_yaml": text}).json()
        assert found["problems"] == [] and found["saved"] == "directory-panel", found
        stored = rt.store.get("adapter", "directory-panel")
        assert stored["tests"][0]["command"] == ["directory-panel", "ready"]


def test_a_service_people_open_still_needs_a_check_on_its_port():
    opened = PORTLESS.replace(
        "    command: [tool, idle]\n",
        "    command: [tool, idle]\n    ports: [{container: 8080, exposure: lan}]\n",
    )
    draft = checked(opened)
    assert any("needs a test" in p for p in draft.problems), draft.problems


def test_what_is_exchanged_over_stdin_is_not_written_down_by_the_node():
    """Podman writes an attached container's output to the node's journal as well. What a
    one-off exchange prints is for the caller, and may hold personal data."""
    w = workload()
    exchanged = one_off_args(w, w.services[0], ["tool", "users"], "tl-panel-1", stdin=True)
    assert "--log-driver=none" in exchanged
    agent_rules.check(exchanged[0], exchanged[1:])  # the node's agent lets it through
    action = one_off_args(w, w.services[0], ["tool", "status"], "tl-action-1")
    assert not any(a.startswith("--log-driver") for a in action)
