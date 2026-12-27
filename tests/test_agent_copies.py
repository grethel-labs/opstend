"""One import per volume on a machine, and nothing starts on a half copied one (#953)."""

import asyncio
import contextlib
import getpass

import pytest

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
