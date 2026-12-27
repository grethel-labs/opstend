"""The agent keeps the commands of a job and stops those that may be cut off (#881)."""

import asyncio
import json
import os
import signal
import ssl

import httpx
import pytest

from opstend import agent_commands
from opstend.adapters import runner as runner_module
from opstend.agent import Agent, AgentRunner
from opstend.agent_commands import Registry, TrackedRunner
from opstend.cluster.remote import ClusterRunner
from opstend.core import inflight


@pytest.fixture
def shell(monkeypatch):
    monkeypatch.setattr(runner_module, "ALLOWED", runner_module.ALLOWED | {"sh", "sleep"})


@pytest.fixture(autouse=True)
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_commands, "SCRATCH", tmp_path / "scratch")


def tracked(registry, stoppable, key="key"):
    return TrackedRunner(registry=registry, key=key, stoppable=stoppable)


async def under_way(registry, key="key"):
    for _ in range(200):
        if found := registry.running(key):
            return found
        await asyncio.sleep(0.02)
    raise AssertionError("the command did not start")


def gone(pid):
    stat = agent_commands._stat(pid)
    return stat is None or stat[0] in "ZX"


async def test_a_stoppable_command_is_stopped_with_everything_it_started(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json", grace=2)
    child = tmp_path / "child"
    command = asyncio.create_task(
        tracked(registry, True).run(["sh", "-c", f"sleep 60 & echo $! > {child}; wait"])
    )
    await under_way(registry)
    while not child.exists() or not child.read_text().strip():
        await asyncio.sleep(0.02)
    assert await registry.stop("key") == []
    result = await command  # not an error: it was asked to
    assert result.stopped and result.code != 0
    assert gone(int(child.read_text()))
    assert registry.entries == {}


async def test_a_command_that_ignores_the_request_is_killed(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json", grace=0.3)
    command = asyncio.create_task(
        tracked(registry, True).run(["sh", "-c", "trap '' TERM; sleep 60"])
    )
    await under_way(registry)
    await asyncio.sleep(0.2)  # until the trap is set
    assert await registry.stop("key") == []
    assert (await command).code == -signal.SIGKILL


async def test_an_unmarked_command_is_never_signalled(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json", grace=0.3)
    command = asyncio.create_task(tracked(registry, False).run(["sleep", "1"]))
    [entry] = await under_way(registry)
    assert os.getpgid(entry.pid) == os.getpgid(0)  # no group of its own, as before
    assert [e.stoppable for e in await registry.stop("key")] == [False]
    result = await command
    assert result.code == 0 and not result.stopped


async def test_what_an_unmarked_command_leaves_behind_does_not_count(tmp_path, shell):
    """A helper that stays (as Podman's do) must not hold a target for good."""
    registry = Registry(tmp_path / "commands.json")
    await tracked(registry, False).run(["sh", "-c", "sleep 3 >/dev/null 2>&1 &"])
    assert registry.running("key") == []


async def test_another_key_sees_and_stops_nothing(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json", grace=0.3)
    command = asyncio.create_task(tracked(registry, True).run(["sleep", "1"]))
    await under_way(registry)
    assert registry.running("other") == []
    assert await registry.stop("other") == []
    assert not (await command).stopped
    assert "key" not in (tmp_path / "commands.json").read_text().replace('"key":', "")


async def test_a_restarted_agent_still_knows_what_it_started(tmp_path, shell):
    path = tmp_path / "commands.json"
    registry = Registry(path, grace=2)
    # The agent that started it is gone, and with it whoever waited for the answer.
    command = asyncio.create_task(tracked(registry, True).run(["sleep", "60"], check=False))
    await under_way(registry)
    assert path.stat().st_mode & 0o777 == 0o600
    again = Registry(path, grace=2)
    assert [e.stoppable for e in again.running("key")] == [True]
    await again.stop("key")
    assert (await command).code == -signal.SIGTERM


@pytest.mark.parametrize(
    "change",
    [{"start": 1}, {"boot": "another"}, {"until": 0.0}, {"pid": 1}, {"pid": "7"}, {"boot": None}],
)
async def test_an_entry_that_no_longer_fits_never_leads_to_a_signal(
    tmp_path, shell, monkeypatch, change
):
    """The number of a process is given out again after a while and after a reboot."""
    path = tmp_path / "commands.json"
    first = Registry(path)
    command = asyncio.create_task(tracked(first, True).run(["sleep", "1"]))
    await under_way(first)
    kept = json.loads(path.read_text())
    for entry in kept.values():
        entry.update(change)
    path.write_text(json.dumps(kept))
    signalled = []
    monkeypatch.setattr(os, "killpg", lambda *a: signalled.append(a))
    assert await Registry(path).stop("key") == []
    assert signalled == []
    await command


@pytest.mark.parametrize("text", ["", "{", "[1]", '{"a": {"pid": 5}}', '{"a": 3}'])
def test_a_broken_file_is_read_as_empty(tmp_path, text):
    (tmp_path / "commands.json").write_text(text)
    assert Registry(tmp_path / "commands.json").entries == {}


async def test_the_timeout_of_a_stoppable_command_ends_its_group(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json")
    child = tmp_path / "child"
    with pytest.raises(runner_module.CommandError):
        await tracked(registry, True).run(
            ["sh", "-c", f"sleep 60 & echo $! > {child}; wait"], timeout=1
        )
    await asyncio.sleep(0.2)
    assert gone(int(child.read_text()))


async def test_over_the_socket_the_service_asks_and_stops_by_the_jobs_key(
    tmp_path, shell, monkeypatch
):
    monkeypatch.setattr("opstend.agent.check", lambda argv: None)
    monkeypatch.setattr(
        "opstend.agent.pwd.getpwnam",
        lambda u: type("P", (), {"pw_uid": os.getuid(), "pw_gid": os.getgid()}),
    )
    agent = Agent(path=tmp_path / "agent.sock")
    server = await asyncio.start_unix_server(agent.handle, path=str(agent.path))
    client = AgentRunner(path=agent.path)
    async with server:
        with inflight.tagged("job-key", True):
            command = asyncio.create_task(client.run(["sleep", "60"]))
        await under_way(agent.registry, "job-key")
        assert await client.commands("job-key") == [True]
        assert await client.commands("job-key", stop=True) == []
        assert (await command).stopped  # no CommandError, though it was checked


async def test_an_agent_of_an_earlier_version_cannot_say(tmp_path):
    """It reads a command from every request, so it answers this one with an error."""

    async def old(reader, writer):
        request = json.loads(await reader.readline())
        answer = (
            {"error": "'argv'"}
            if "argv" not in request
            else {"code": 0, "stdout": "", "stderr": ""}
        )
        writer.write(json.dumps(answer).encode() + b"\n")
        writer.close()

    server = await asyncio.start_unix_server(old, path=str(tmp_path / "old.sock"))
    client = AgentRunner(path=tmp_path / "old.sock")
    async with server:
        assert await client.commands("job-key", stop=True) is None
        with inflight.tagged("job-key", True):  # the new fields are no harm to it
            assert (await client.run(["uname"])).code == 0


async def test_a_new_agent_serves_a_service_of_an_earlier_version(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "opstend.agent.pwd.getpwnam", lambda u: type("P", (), {"pw_uid": os.getuid()})
    )
    agent = Agent(path=tmp_path / "agent.sock")
    server = await asyncio.start_unix_server(agent.handle, path=str(agent.path))
    async with server:
        assert (await AgentRunner(path=agent.path).run(["uname"])).code == 0
    assert not (tmp_path / "commands.json").exists()


async def test_between_leader_and_node_of_different_versions_nothing_breaks(monkeypatch):
    """A node of an earlier version ignores the new fields of a command and has no path to
    ask about commands; a new leader then only waits, as before."""
    sent = []

    def old_node(request):
        sent.append(json.loads(request.content))
        if request.url.path == "/cluster/commands":
            return httpx.Response(404)
        return httpx.Response(200, json={"code": 0, "stdout": "ok", "stderr": ""})

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(transport=httpx.MockTransport(old_node), timeout=kw["timeout"]),
    )
    node = ClusterRunner(lambda: "https://node-b", ssl.create_default_context, "node-b")
    with inflight.tagged("job-key", True):
        assert (await node.run(["uname"])).stdout == "ok"
    assert sent[0]["key"] == "job-key" and sent[0]["stoppable"] is True
    assert await node.commands("job-key", stop=True) is None
    assert (await node.run(["uname"])).code == 0
    assert "key" not in sent[-1]  # outside a job nothing is added


async def test_what_a_stopped_command_left_in_its_temporary_folder_goes_with_it(tmp_path, shell):
    registry = Registry(tmp_path / "commands.json", grace=2)
    command = asyncio.create_task(
        tracked(registry, True).run(["sh", "-c", "echo half > $TMPDIR/blob; sleep 60"])
    )
    await under_way(registry)
    while not list((tmp_path / "scratch").glob("opstend-command-*/blob")):
        await asyncio.sleep(0.02)
    await registry.stop("key")
    await command
    assert list((tmp_path / "scratch").glob("opstend-command-*")) == []


async def test_a_started_agent_removes_the_folders_no_command_uses(tmp_path, shell):
    scratch = tmp_path / "scratch"
    path = tmp_path / "commands.json"
    registry = Registry(path, grace=2)
    command = asyncio.create_task(tracked(registry, True).run(["sleep", "60"], check=False))
    await under_way(registry)
    [used] = scratch.glob("opstend-command-*")
    left = scratch / "opstend-command-left"
    left.mkdir()
    (left / "blob").write_text("half an image")
    other = scratch / "not-ours"
    other.mkdir()
    # An agent that starts again looks before it listens, and removes afterwards.
    stale = Registry(path).stale()
    later = scratch / "opstend-command-new"
    later.mkdir()
    agent_commands.remove_folders(stale)
    assert later.exists()
    assert used.exists() and other.exists() and not left.exists()
    await Registry(path, grace=2).stop("key")
    await command


# -- sealing a job's key (#953) ------------------------------------------------


@pytest.fixture
def served(tmp_path, monkeypatch):
    monkeypatch.setattr("opstend.agent.check", lambda argv: None)
    monkeypatch.setattr(
        "opstend.agent.pwd.getpwnam",
        lambda u: type("P", (), {"pw_uid": os.getuid(), "pw_gid": os.getgid()}),
    )
    agent = Agent(path=tmp_path / "agent.sock")
    return agent, AgentRunner(path=agent.path)


async def test_a_sealed_key_starts_nothing_any_more(tmp_path, shell, served):
    """An old leader that was cut off and sends its next command after the seal."""
    agent, client = served
    mark = tmp_path / "ran"
    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        assert await client.commands("job-key", seal=True) == []
        with inflight.tagged("job-key", False), pytest.raises(PermissionError):
            await client.run(["sh", "-c", f"touch {mark}"])
        assert not mark.exists()
        with inflight.tagged("another-key", False):
            assert (await client.run(["uname"])).code == 0


async def test_a_seal_is_kept_over_a_restart_of_the_agent(tmp_path):
    Registry(tmp_path / "commands.json").seal("job-key")
    again = Registry(tmp_path / "commands.json")
    assert again.sealed("job-key") and not again.sealed("another-key")
    kept = tmp_path / "sealed.json"
    assert kept.stat().st_mode & 0o777 == 0o600
    assert "job-key" not in kept.read_text()


async def test_seals_long_past_are_dropped(tmp_path, monkeypatch):
    registry = Registry(tmp_path / "commands.json")
    now = agent_commands.time.time()
    monkeypatch.setattr(agent_commands.time, "time", lambda: now - agent_commands.SEAL_KEPT - 1)
    registry.seal("old-key")
    monkeypatch.setattr(agent_commands.time, "time", lambda: now)
    registry.seal("new-key")
    assert not registry.sealed("old-key") and registry.sealed("new-key")


async def test_a_command_under_way_at_the_seal_is_reported_and_left_to_run(tmp_path, shell, served):
    agent, client = served
    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        with inflight.tagged("job-key", True):
            command = asyncio.create_task(client.run(["sleep", "1"]))
        await under_way(agent.registry, "job-key")
        assert await client.commands("job-key", seal=True) == [True]
        assert (await command).code == 0  # not cut off
        assert await client.commands("job-key", seal=True) == []


async def test_a_command_accepted_but_not_started_yet_counts_as_under_way(
    served, shell, monkeypatch
):
    """Between the check of the seal and the start of the process the agent may wait."""
    agent, client = served
    waiting, go_on = asyncio.Event(), asyncio.Event()
    started = TrackedRunner.run

    async def slow(self, argv, **kw):
        waiting.set()
        await go_on.wait()
        return await started(self, argv, **kw)

    monkeypatch.setattr(TrackedRunner, "run", slow)
    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        with inflight.tagged("job-key", False):
            command = asyncio.create_task(client.run(["uname"]))
        await waiting.wait()
        assert await client.commands("job-key", seal=True) == [False]
        go_on.set()
        await command
        assert await client.commands("job-key", seal=True) == []


async def test_an_agent_that_cannot_seal_is_no_proof(tmp_path):
    """One of an earlier version answers what runs and knows nothing of a seal."""

    async def old(reader, writer):
        await reader.readline()
        writer.write(b'{"commands": []}\n')
        writer.close()

    async with await asyncio.start_unix_server(old, path=str(tmp_path / "old.sock")):
        assert await AgentRunner(path=tmp_path / "old.sock").commands("k", seal=True) is None


async def test_a_node_that_cannot_seal_is_no_proof(monkeypatch):
    answers = [{"commands": []}, {"commands": [], "sealed": True}]
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answers.pop(0))),
            timeout=kw["timeout"],
        ),
    )
    node = ClusterRunner(lambda: "https://node-b", ssl.create_default_context, "node-b")
    assert await node.commands("k", seal=True) is None
    assert await node.commands("k", seal=True) == []


# -- the data streams are commands of the job too (#953) -----------------------


async def test_a_sealed_key_writes_no_volume_any_more(tmp_path, served, monkeypatch):
    from opstend.workloads import stream

    agent, client = served
    mark = tmp_path / "written"
    monkeypatch.setattr(Agent, "volume_command", lambda self, d, v: ["sh", "-c", f"touch {mark}"])

    async def chunks():
        yield b"data"

    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        assert await client.commands("job-key", seal=True) == []
        with inflight.tagged("job-key", False), pytest.raises(RuntimeError, match="sealed"):
            await stream.import_stream("opstend-app-data", {}, chunks(), agent.path)
    assert not mark.exists()


async def test_a_volume_being_written_counts_as_under_way(tmp_path, served, monkeypatch):
    from opstend.workloads import stream

    agent, client = served
    monkeypatch.setattr(
        Agent, "volume_command", lambda self, d, v: ["sh", "-c", "cat >/dev/null; echo '{}'"]
    )
    more = asyncio.Event()

    async def chunks():
        yield b"data"
        await more.wait()

    async with await asyncio.start_unix_server(agent.handle, path=str(agent.path)):
        with inflight.tagged("job-key", False):
            copy = asyncio.create_task(
                stream.import_stream("opstend-app-data", {}, chunks(), agent.path)
            )
        for _ in range(200):
            if await client.commands("job-key"):
                break
            await asyncio.sleep(0.02)
        assert await client.commands("job-key", seal=True) == [False]
        more.set()
        await copy
        assert await client.commands("job-key", seal=True) == []


async def test_a_list_of_seals_that_cannot_be_read_refuses_every_job(tmp_path):
    (tmp_path / "sealed.json").write_text("{half")
    registry = Registry(tmp_path / "commands.json")
    refused = pytest.raises(PermissionError, match=r"sealed\.json")
    with refused, registry.accepting("any-key"):
        pass
