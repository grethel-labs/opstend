"""A copy between two nodes when one of them restarts in the middle (#848).

Seen on two nodes: the one that kept a backup restarted for its own update while the other
fetched the backup to try a new version. The try failed, and the version got the blame.

Two runtimes talk over a real HTTP connection here; only TLS and the host agent are stood
in for.
"""

import asyncio
import socket
from types import SimpleNamespace

import httpx
import pytest
import uvicorn

from opstend.adapters.runner import Result
from opstend.cluster import node as cluster_node
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import backups, copying, stream

VOLUME = "backup:notes/aaaaaaaa/opstend-notes-db"
INTO = {"into": "opstend-vfy-db", "idmap": []}
PARTS = [b"one ", b"two ", b"three"]


class Caller:
    """Stands in for the TLS layer: every request comes from this node."""

    def of(self, _scope):
        return SimpleNamespace(node_id="node-a")


class Node:
    """A node that listens, and can go away and come back on the same port."""

    def __init__(self, rt, port=0):
        self.rt, self.port, self.server = rt, port, None

    async def up(self):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.port))
        self.port = sock.getsockname()[1]
        app = cluster_node.cluster_app(self.rt, Caller())
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="off"))
        self.task = asyncio.create_task(self.server.serve(sockets=[sock]))
        while not self.server.started:
            await asyncio.sleep(0.01)

    async def down(self):
        self.server.should_exit = self.server.force_exit = True
        await self.task


@pytest.fixture
async def pair(monkeypatch):
    """Node a leads and fetches; node b keeps the backup. `sent`: what b was asked for."""
    a, b = (Runtime(Config(), demo=True, demo_delay=0.0) for _ in "ab")
    a.config.node.id, b.config.node.id = "node-a", "node-b"
    a.raft.voters = b.raft.voters = ["node-a", "node-b"]
    for rt in (a, b):
        monkeypatch.setattr(rt, "own_hosts", lambda: ["linux:me"])
        rt.identity = SimpleNamespace(client_context=lambda: False)
        for name in "ab":
            rt.store.put("node", f"node-{name}", {"id": f"node-{name}", "name": f"host-{name}"})
    node = Node(b)
    await node.up()
    peers = f'{{"node-b": "http://127.0.0.1:{node.port}"}}'
    a.store.set_meta("peers", peers)
    monkeypatch.setattr(copying, "PAUSE", 0.05)
    world = SimpleNamespace(a=a, b=b, node=node, sent=[], got=[], cut=[], tickets=[])

    async def export(volume, options, path=None):
        world.sent.append((volume, options))
        fault = world.cut.pop(0) if world.cut else None
        for n, part in enumerate(PARTS):
            if n == 1 and fault is not None:
                await fault()
            yield part

    async def receive(into, options, chunks, path=None):
        data = b"".join([c async for c in chunks])
        world.got.append((into, options, data))
        if data != b"".join(PARTS):
            raise RuntimeError(
                "ValueError: the copy is incomplete (no manifest); nothing was deleted"
            )
        return {"manifest": {"files": {}}, "bytes": len(data), "files": 1}

    monkeypatch.setattr(stream, "export_stream", export)
    monkeypatch.setattr(stream, "import_stream", receive)
    redeem = b.redeem_export

    def redeemed(ticket, volume, node_id):
        world.tickets.append(ticket)
        return redeem(ticket, volume, node_id)

    monkeypatch.setattr(b, "redeem_export", redeemed)
    world.fetch = lambda: a.pull_volume("node-a", VOLUME, "node-b", {"idmap": []}, dict(INTO))
    yield world
    if not node.task.done():
        await node.down()


async def broken():
    raise ConnectionResetError("the service ended")


async def test_a_copy_that_breaks_off_is_made_again_as_it_was_approved(pair):
    pair.cut = [broken]
    result = await pair.fetch()
    assert result["bytes"] == len(b"".join(PARTS))
    # The same volume, options and target each time; only the ticket is new.
    assert pair.sent == [(VOLUME, {"idmap": []})] * 2
    assert pair.got == [("opstend-vfy-db", INTO, b"".join(PARTS))]
    assert len(set(pair.tickets)) == len(pair.tickets) == 2


async def test_a_copy_waits_for_a_node_that_is_away_when_it_starts(pair):
    await pair.node.down()
    fetching = asyncio.create_task(pair.fetch())
    await asyncio.sleep(0.2)
    assert not fetching.done()
    await pair.node.up()
    assert (await asyncio.wait_for(fetching, 10))["files"] == 1


async def test_a_copy_cut_short_by_the_agent_is_made_again_a_few_times_only(pair, monkeypatch):
    """The agent at the source stops: the connection ends properly, the data does not."""
    short = stream.export_stream

    async def cut_short(volume, options, path=None):
        async for part in short(volume, options):
            yield part
            return

    monkeypatch.setattr(stream, "export_stream", cut_short)
    with pytest.raises(copying.Incomplete, match="incomplete"):
        await pair.fetch()
    assert len(pair.sent) == copying.MAX_INCOMPLETE + 1
    monkeypatch.setattr(stream, "export_stream", short)
    await pair.fetch()


async def test_a_fault_that_is_not_the_connection_is_told_at_once(pair, monkeypatch):
    async def full(into, options, chunks, path=None):
        raise RuntimeError("No space left on device")

    monkeypatch.setattr(stream, "import_stream", full)
    with pytest.raises(RuntimeError, match="No space left"):
        await pair.fetch()
    assert len(pair.sent) == 1


async def test_a_node_that_stays_away_is_named_in_plain_words(pair, monkeypatch):
    monkeypatch.setattr(copying, "PATIENT", 0.2)
    await pair.node.down()
    with copying.patiently(), pytest.raises(copying.Interrupted) as told:
        await pair.fetch()
    text = str(told.value)
    assert "from host-b to host-a" in text and "1 minute did not help" in text
    assert "chunked" not in text and "attempts failed" not in text


async def test_a_connection_that_keeps_breaking_off_is_given_up(pair, monkeypatch):
    monkeypatch.setattr(copying, "UNDER_WAY", 0.0)
    pair.cut = [broken] * 50
    with pytest.raises(copying.Interrupted):
        await pair.fetch()
    assert len(pair.sent) == copying.MAX_BREAKS + 1


async def test_a_receiver_that_loses_the_source_is_asked_again(pair, monkeypatch):
    """Node b receives here (a backup): it answers that it lost the source."""
    tries = []

    async def pull_here(*args):
        tries.append(args[:4])
        if len(tries) == 1:
            raise copying.BrokenOff("peer closed connection")
        return {"bytes": 1}

    monkeypatch.setattr(pair.b, "pull_volume_here", pull_here)
    done = await pair.a.pull_volume("node-b", "opstend-notes-db", "node-a", {"x": 1}, {"y": 2})
    assert done == {"bytes": 1}
    assert tries == [("opstend-notes-db", "node-a", {"x": 1}, {"y": 2})] * 2


# --- the keeping host ------------------------------------------------------------------


class Keeper:
    def __init__(self, *faults):
        self.faults, self.asked = list(faults), 0

    async def run(self, argv, **_kwargs):
        self.asked += 1
        if self.faults:
            raise self.faults.pop(0)
        return Result(argv, 0, '{"ok": true}', "")


async def test_the_keeping_host_is_asked_again_only_while_nothing_was_sent(monkeypatch):
    monkeypatch.setattr(copying, "PAUSE", 0.0)
    away = Keeper(httpx.ConnectError("refused"), httpx.ConnectTimeout("late"))
    assert await backups.store_call(away, "open", "k", waits=True) == {"ok": True}
    assert away.asked == 3

    lost = Keeper(httpx.ReadError("gone"))  # it may have begun
    with pytest.raises(copying.Interrupted):
        await backups.store_call(lost, "commit", "k", waits=True)
    assert lost.asked == 1

    regular = Keeper(httpx.ConnectError("refused"))  # a regular look at every node
    with pytest.raises(copying.BrokenOff):
        await backups.store_call(regular, "survey", "k")
    assert regular.asked == 1


async def test_only_what_stops_nothing_waits_long(monkeypatch):
    """The second pass of a backup runs while the application is stopped."""
    from test_backups import app, new_record, sides

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    source, storage = sides([])
    seen = []

    async def pull(target, volume, src, out, into):
        seen.append((source.runner.up, copying._patience.get()))
        return {"manifest": {"files": {}}, "bytes": 0}

    w = app()
    await backups.create(w, new_record(w), source, storage, pull)
    assert seen == [(True, copying.PATIENT), (False, copying.BRIEF)]


async def test_an_application_stopped_for_a_copy_runs_again_when_the_node_stays_away(monkeypatch):
    """It waits `BRIEF`, not longer; then the backup fails and the application is back."""
    from test_backups import app, new_record, sides

    clock = [1000.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
    sleep = asyncio.sleep

    async def pause(seconds):
        clock[0] += seconds
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", pause)
    source, storage = sides([])
    stopped = []

    async def pull(target, volume, src, out, into):
        async def once():
            if source.runner.up:
                return {"manifest": {"files": {}}, "bytes": 0}
            stopped.append(clock[0])
            raise copying.BrokenOff("All connection attempts failed")

        return await copying.persist(once, lambda m: copying.not_copied("b", "a", m))

    w = app()
    with pytest.raises(copying.Interrupted, match="for 2 minutes did not help"):
        await backups.create(w, new_record(w), source, storage, pull)
    assert stopped[-1] - stopped[0] == copying.BRIEF
    assert source.runner.up


async def test_the_time_told_is_the_wait_and_not_the_copy_before_it(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
    sleep = asyncio.sleep

    async def pause(seconds):
        clock[0] += seconds
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", pause)
    lasts = [900.0]  # the first try copied for a quarter of an hour

    async def once():
        clock[0] += lasts.pop() if lasts else 0.0
        raise copying.BrokenOff("gone")

    told = []
    with pytest.raises(copying.Interrupted):
        await copying.persist(once, lambda m: told.append(m) or str(m))
    assert told == [2]
