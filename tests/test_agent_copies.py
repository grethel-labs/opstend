"""One import per volume on a machine, and nothing starts on a half copied one (#953)."""

import asyncio
import contextlib
import getpass
import json
import pathlib

import pytest

from opstend import agent_rules
from opstend.adapters.runner import Result, Runner
from opstend.agent import Agent, AgentRunner
from opstend.core import inflight
from opstend.workloads import copying, stream

VOLUME = "opstend-app-data"


class Host(Runner):
    """The machine behind the agent: one container mounts the volume."""

    def __init__(self) -> None:
        super().__init__()
        self.ran: list[list[str]] = []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.ran.append(argv)
        out = f"{VOLUME} \n" if "inspect" in argv and "app-web" in argv else ""
        return Result(argv, 0, out, "")


class Copy:
    """One import whose data the test sends piece by piece."""

    def __init__(self, path, key: str, payload: bytes = b"data", volume: str = VOLUME) -> None:
        self.more = asyncio.Event()

        async def chunks():
            yield payload
            await self.more.wait()

        with inflight.tagged(key, False):
            self.task = asyncio.create_task(stream.import_stream(volume, {}, chunks(), path))

    async def done(self):
        self.more.set()
        return await asyncio.wait_for(self.task, 5)


@pytest.fixture
def agent(tmp_path, monkeypatch):
    # Each writer notes who it is, then what it was given, then answers.
    log = tmp_path / "writes"
    script = f'echo "start $$" >>{log}; read options; cat >>{log}; echo "{{}}"'
    monkeypatch.setattr(Agent, "volume_command", lambda self, d, v: ["sh", "-c", script])
    # What a command may look like is not at test here.
    monkeypatch.setattr("opstend.agent.check", lambda argv: None)
    made = Agent(user=getpass.getuser(), path=tmp_path / "agent.sock", runner=Host())
    made.written = log
    return made


@pytest.fixture
async def served(agent):
    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        yield agent


async def under_way(agent, volume: str = VOLUME) -> None:
    for _ in range(300):
        if volume in agent.imports and agent.written.exists():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the import did not begin")


def writers(agent) -> int:
    return agent.written.read_text().count("start ")


async def test_a_second_import_of_another_job_is_turned_away(served):
    first = Copy(served.path, "job-1")
    await under_way(served)
    for key in ("job-2", ""):
        with pytest.raises(copying.BrokenOff, match="copied here"):
            await Copy(served.path, key).done()
    assert writers(served) == 1
    assert await first.done() == {}
    assert served.imports == {}
    assert await Copy(served.path, "job-2").done() == {}


async def test_without_a_job_an_import_never_replaces_another(served):
    first = Copy(served.path, "")
    await under_way(served)
    with pytest.raises(copying.BrokenOff):
        await Copy(served.path, "").done()
    assert await first.done() == {}


async def test_the_same_job_asking_again_replaces_its_own_import(served):
    first = Copy(served.path, "job-1", b"old\n")
    await under_way(served)
    old = served.imports[VOLUME]
    second = Copy(served.path, "job-1", b"new\n")
    assert await second.done() == {}
    assert old[1].done(), "the old writer is gone before the new one writes"
    with pytest.raises(ConnectionError):
        await first.done()
    lines = served.written.read_text().split()
    assert lines.index("new") > max(i for i, x in enumerate(lines) if x == "old")
    assert served.imports == {}


def alive(pid: int) -> bool:
    try:
        return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


async def test_a_replaced_import_leaves_none_of_its_processes(served, tmp_path, monkeypatch):
    """What the writer started holds its pipes and could write on: it ends with it."""
    pids = tmp_path / "pids"
    script = f"read options; sh -c 'echo $$ >>{pids}; exec cat >/dev/null'; echo \"{{}}\""
    monkeypatch.setattr(Agent, "volume_command", lambda self, d, v: ["sh", "-c", script])
    first = Copy(served.path, "job-1")
    for _ in range(300):
        if pids.exists() and pids.read_text().endswith("\n"):
            break
        await asyncio.sleep(0.01)
    old = int(pids.read_text().split()[0])
    assert alive(old)
    assert await Copy(served.path, "job-1").done() == {}
    assert not alive(old)
    with pytest.raises(ConnectionError):
        await first.done()


async def test_an_import_whose_sender_is_reset_ends(agent):
    """Its writer is told that nothing more comes, so the volume is free again."""

    class Reset:
        async def read(self, _: int) -> bytes:
            raise ConnectionResetError

    class Answer:
        def write(self, _: bytes) -> None: ...

        async def drain(self) -> None: ...

    await asyncio.wait_for(agent._copy("import", VOLUME, b"{}\n", Reset(), Answer()), 5)


async def test_another_volume_is_not_held(served):
    first = Copy(served.path, "job-1")
    await under_way(served)
    assert await Copy(served.path, "job-2", volume="opstend-other-data").done() == {}
    await first.done()


async def test_a_writer_that_cannot_start_frees_the_volume(served, monkeypatch):
    monkeypatch.setattr(Agent, "volume_command", lambda self, d, v: ["/nonexistent/program"])
    with contextlib.suppress(RuntimeError, ConnectionError, OSError):
        await Copy(served.path, "job-1").done()
    assert served.imports == {}


async def test_a_sealed_job_never_gets_as_far_as_the_running_import(served):
    client = AgentRunner(served.path)
    first = Copy(served.path, "job-new")
    await under_way(served)
    assert await client.commands("job-old", seal=True) == []
    with pytest.raises(RuntimeError, match="sealed"):
        await Copy(served.path, "job-old").done()
    assert await first.done() == {}


@pytest.mark.parametrize(
    "argv",
    [
        ["podman", "start", "app-web"],
        ["podman", "restart", "--time", "10", "app-web"],
        ["podman", "container", "start", "app-web"],
        ["podman", "start", "--all"],
        [
            "podman",
            "run",
            "--cap-drop=ALL",
            "--detach",
            "--name",
            "x",
            "--volume",
            f"{VOLUME}:/d",
            "image:1",
        ],
        ["podman", "run", "--cap-drop=ALL", f"--volume={VOLUME}:/d", "image:1"],
    ],
)
async def test_nothing_starts_on_a_volume_while_it_is_copied_to(served, argv):
    client = AgentRunner(served.path)
    first = Copy(served.path, "job-1")
    await under_way(served)
    with pytest.raises(PermissionError, match="copied here"):
        await client.run(argv)
    assert argv not in served.runner.ran
    await first.done()
    await client.run(argv)
    assert argv in served.runner.ran


async def test_what_does_not_touch_the_volume_runs_during_a_copy(served):
    client = AgentRunner(served.path)
    first = Copy(served.path, "job-1")
    await under_way(served)
    for argv in (
        ["podman", "start", "unrelated"],
        ["podman", "stop", "app-web"],
        [
            "podman",
            "create",
            "--cap-drop=ALL",
            "--name",
            "x",
            "--volume",
            f"{VOLUME}:/d",
            "image:1",
        ],
    ):
        await client.run(argv)
        assert argv in served.runner.ran
    await first.done()


LXC = "lxc:web-db/data"


def guest(request: dict) -> tuple[list[str], bytes]:
    return ["/usr/bin/opstend", "lxc-guest"], json.dumps(request).encode()


@pytest.mark.parametrize(
    "request_",
    [
        {"action": "power", "verb": "start", "names": ["web-db"]},
        {"action": "power", "names": ["web-egress", "web-db"]},
        {"action": "power", "verb": "restart", "names": ["web-db"]},
        {"action": "power", "verb": "start", "workload": "web"},
        {"action": "deploy", "workload": "web", "units": [{"name": "web-db"}]},
        {"action": "deploy", "workload": "web", "units": [{"name": "web-db"}], "start": False},
    ],
)
async def test_no_proxmox_container_starts_while_its_data_is_copied_to(served, request_):
    client = AgentRunner(served.path)
    argv, stdin = guest(request_)
    first = Copy(served.path, "job-1", volume=LXC)
    await under_way(served, LXC)
    with pytest.raises(PermissionError, match="copied here"):
        await client.run(argv, input_data=stdin)
    assert argv not in served.runner.ran
    await first.done()
    await client.run(argv, input_data=stdin)
    assert argv in served.runner.ran


@pytest.mark.parametrize(
    "request_",
    [
        {"action": "power", "verb": "start", "names": ["other-db"]},
        {"action": "power", "verb": "stop", "names": ["web-db"]},
        {"action": "state", "names": ["web-db"]},
        {"action": "deploy", "workload": "other", "units": [{"name": "other-db"}]},
    ],
)
async def test_the_rest_of_the_proxmox_helper_runs_during_a_copy(served, request_):
    argv, stdin = guest(request_)
    first = Copy(served.path, "job-1", volume=LXC)
    await under_way(served, LXC)
    await AgentRunner(served.path).run(argv, input_data=stdin)
    assert argv in served.runner.ran
    await first.done()


class Deaf(Host):
    """Podman cannot say what a container mounts."""

    def __init__(self, stderr: str) -> None:
        super().__init__()
        self.stderr = stderr

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if "inspect" in argv:
            return Result(argv, 125, "", self.stderr)
        return await super().run(argv, check=check)


async def test_a_container_podman_cannot_look_at_does_not_start_during_a_copy(served):
    served.runner = Deaf("Error: database is locked")
    argv = ["podman", "start", "app-web"]
    first = Copy(served.path, "job-1")
    await under_way(served)
    with pytest.raises(PermissionError, match="copied here"):
        await AgentRunner(served.path).run(argv)
    assert argv not in served.runner.ran
    await first.done()


@pytest.mark.parametrize(
    "stderr",
    [
        'Error: no such container "gone"',
        "Error: no such object: gone",
        "Error: No such container: x",
    ],
)
async def test_a_container_that_is_not_there_holds_nothing_back(served, stderr):
    served.runner = Deaf(stderr)
    argv = ["podman", "start", "gone"]
    first = Copy(served.path, "job-1")
    await under_way(served)
    await AgentRunner(served.path).run(argv)
    assert argv in served.runner.ran
    await first.done()


async def test_a_copy_that_begins_while_podman_is_asked_is_seen(served):
    second: list[Copy] = []

    class Slow(Host):
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            if "inspect" in argv:
                second.append(Copy(served.path, "job-2"))
                await under_way(served)
            return await super().run(argv, check=check)

    served.runner = Slow()
    first = Copy(served.path, "job-1", volume="opstend-other-data")
    await under_way(served, "opstend-other-data")
    with pytest.raises(PermissionError, match="copied here"):
        await AgentRunner(served.path).run(["podman", "start", "app-web"])
    await second[0].done()
    await first.done()


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["podman", "start", "--all=true"], (["*"], [])),
        (["podman", "restart", "--all=false", "a"], (["a"], [])),
        (["podman", "restart", "-s", "TERM", "a"], (["a"], [])),
        (["podman", "restart", "--signal", "TERM", "a"], (["a"], [])),
    ],
)
def test_what_a_start_names(argv, expected):
    assert agent_rules.starts(argv) == expected
