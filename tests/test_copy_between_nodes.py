"""A copy between two nodes when one of them restarts in the middle (#848).

Seen on two nodes: the one that kept a backup restarted for its own update while the other
fetched the backup to try a new version. The try failed, and the version got the blame.

Two runtimes talk over a real HTTP connection here; only TLS and the host agent are stood
in for.
"""

import asyncio
import io
import os
import socket
import ssl
from types import SimpleNamespace

import httpx
import pytest
import uvicorn

from opstend import i18n
from opstend.adapters.runner import Result
from opstend.cluster import node as cluster_node
from opstend.config import Config
from opstend.core import inflight
from opstend.runtime import Runtime
from opstend.workloads import backups, copying, stream, transfer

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
        rt.identity = SimpleNamespace(client_context=lambda node: ssl.create_default_context())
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


@pytest.mark.parametrize(("target", "source"), [("node-a", "node-b"), ("node-b", "node-a")])
async def test_a_target_that_stays_busy_is_not_called_a_broken_connection(
    pair, monkeypatch, target, source
):
    """Another copy still writes there: that is what people read, not that a line broke."""
    monkeypatch.setattr(copying, "PATIENT", 0.2)

    async def busy(into, options, chunks, path=None):
        raise copying.Busy(inflight.copying_here())

    if target == "node-a":
        monkeypatch.setattr(stream, "import_stream", busy)
    else:

        async def pull_here(*args):
            await busy("", {}, None)

        monkeypatch.setattr(pair.b, "pull_volume_here", pull_here)
    with copying.patiently(), pytest.raises(copying.Interrupted) as told:
        await pair.a.pull_volume(target, VOLUME, source, {"idmap": []}, dict(INTO))
    text = str(told.value)
    name = target.replace("node", "host")
    assert f"another copy still writes into this data on {name}" in text
    assert "broke off" not in text


async def test_a_reason_an_older_node_cannot_read_is_still_said_clearly(pair, monkeypatch):
    """The source says why it cannot read; a node of an earlier release refuses that entry."""

    async def old(*args):
        raise RuntimeError("ValueError: unsafe path in the copy: '../.opstend-error'")

    monkeypatch.setattr(pair.b, "pull_volume_here", old)
    with pytest.raises(RuntimeError) as told:
        await pair.a.pull_volume("node-b", VOLUME, "node-a", {}, dict(INTO))
    said = str(told.value)
    assert "host-b runs an older version" in said and "on host-a" in said
    assert "unsafe path" not in said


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


# --- the node that restarts --------------------------------------------------------------


@pytest.fixture
def announced(pair, monkeypatch, tmp_path):
    """Node b follows and is about to restart for its update; `held()` is what it lists."""
    from opstend.cluster.consensus import Role
    from opstend.updates import selfupdate

    pair.b.raft.role, pair.b.raft.leader_id = Role.FOLLOWER, "node-a"
    pair.b.data_dir = tmp_path
    pair.b.store.put("workload", "notes", {"id": "notes", "name": "Notes"})
    real = selfupdate.announced
    monkeypatch.setattr(selfupdate, "announced", lambda: real(tmp_path))
    selfupdate.announce(tmp_path, "9.9.9", 0)

    async def held():
        await pair.b._watch_restart()
        return selfupdate.running_jobs(tmp_path / selfupdate.HOLDS)

    return SimpleNamespace(held=held, root=tmp_path)


async def test_a_node_does_not_restart_while_it_delivers_a_copy(pair, announced):
    under_way, go_on = asyncio.Event(), asyncio.Event()

    async def slow():
        under_way.set()
        await go_on.wait()

    pair.cut = [slow]
    assert await announced.held() == []
    fetching = asyncio.create_task(pair.fetch())
    await under_way.wait()
    assert await announced.held() == ["copying the data of Notes"]
    assert pair.b._restart_waits("node-b") == ["copying the data of Notes"]
    go_on.set()
    await fetching
    assert await announced.held() == [], "nothing keeps it any longer"
    assert len(pair.sent) == 1


async def test_a_copy_that_broke_off_no_longer_keeps_the_node(pair, announced):
    pair.cut = [broken]
    await pair.fetch()
    assert await announced.held() == []


async def test_the_update_gives_up_after_the_same_limit_as_for_jobs(pair, announced):
    """No second number: what is listed is what `_let_jobs_finish` waits `JOB_GRACE` for."""
    from datetime import UTC, datetime

    from opstend.updates import selfupdate

    updater = selfupdate.SelfUpdater.__new__(selfupdate.SelfUpdater)
    updater.holds = announced.root / selfupdate.HOLDS
    updater.layout = SimpleNamespace(root=announced.root)
    now = [0.0]
    updater.clock = lambda: now[0]
    updater.wait = lambda seconds: now.__setitem__(0, now[0] + seconds)
    with pair.b.copies.of(VOLUME):
        assert await announced.held()
        with pytest.raises(selfupdate.JobsStillRun, match="copying the data of Notes"):
            updater._let_jobs_finish("9.9.9", datetime.now(UTC))
    assert now[0] == selfupdate.JOB_GRACE


async def test_storing_a_backup_keeps_the_node_too(pair, announced, monkeypatch):
    from opstend import agent
    from opstend.workloads.plan import OPSTEND

    seen = []

    async def run(self, argv, **_kwargs):
        seen.append(await announced.held())
        return Result(argv, 0, "{}", "")

    monkeypatch.setattr(agent.AgentRunner, "run", run)
    url = f"http://127.0.0.1:{pair.node.port}/cluster/exec"
    import base64

    request = b'{"op": "commit", "workload": "notes", "backup": "aaaaaaaa"}\n'
    async with httpx.AsyncClient() as c:
        for argv, body in (
            ([OPSTEND, "backup-store"], request),
            ([OPSTEND, "backup-store"], b'{"op": "survey", "workload": "notes"}\n'),
            (["true"], request),
        ):
            sent = {"argv": argv, "stdin": base64.b64encode(body).decode()}
            assert (await c.post(url, json=sent)).status_code == 200
    assert seen == [["copying the data of Notes"], [], []]


# --- nodes of different versions --------------------------------------------------------


async def beat(rt, monkeypatch, **more):
    """Node b's heartbeat as the leading node a receives it."""
    monkeypatch.setattr(Caller, "of", lambda *_: SimpleNamespace(node_id="node-b"))
    app = cluster_node.cluster_app(rt, Caller())

    async def write(command):
        rt.store.apply(command)

    monkeypatch.setattr(rt, "write", write)
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://a") as c:
        answer = await c.post("/cluster/heartbeat", json={"id": "node-b", "version": "1", **more})
    assert answer.status_code == 200, answer.text


async def test_the_leader_hears_what_a_node_waits_for(pair, monkeypatch):
    a = pair.a
    await beat(a, monkeypatch, restart_waits=["copying the data of Notes", "x\ny" * 200])
    waits = a._restart_waits("node-b")
    assert waits[0] == "copying the data of Notes"
    assert "\n" not in waits[1] and len(waits[1]) <= 200
    await beat(a, monkeypatch, restart_waits=[])
    assert a._restart_waits("node-b") == []
    await beat(a, monkeypatch, restart_waits=None)
    assert a._restart_waits("node-b") is None
    # Gone silent in the middle: what it said last does not hold the rollout for ever.
    await beat(a, monkeypatch, restart_waits=["copying the data of Notes"])
    doc = a.store.get("node", "node-b")
    a.store.put("node", "node-b", {**doc, "last_seen": "2026-01-01T00:00:00+00:00"})
    assert a._restart_waits("node-b") is None


async def test_an_earlier_node_says_nothing_and_its_copies_are_made_again(pair, monkeypatch):
    """The keeping node runs the version before: no field, and no waiting."""
    pair.cut = [broken]
    assert (await pair.fetch())["files"] == 1
    await beat(pair.a, monkeypatch)
    assert pair.a._restart_waits("node-b") is None


async def test_a_leader_ignores_what_it_does_not_know_in_a_heartbeat(pair, monkeypatch):
    """Why an earlier leader gets along with the new field: it takes what it knows by name.
    Shown with a field this version does not know."""
    await beat(pair.a, monkeypatch, of_a_later_version=["x"])
    assert "of_a_later_version" not in pair.a.store.get("node", "node-b")


async def test_a_stopped_application_waits_for_one_limit_however_often_the_copy_breaks(
    monkeypatch,
):
    """A try that ran long before it broke off does not begin the wait anew while the
    application is stopped (#873)."""
    clock = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
    sleep = asyncio.sleep

    async def pause(seconds):
        clock[0] += seconds
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", pause)
    one_try = 100.0
    broke: list[float] = []

    async def once():
        clock[0] += one_try
        broke.append(clock[0])
        raise copying.BrokenOff("gone")

    with copying.stopped(), pytest.raises(copying.Interrupted):
        await copying.persist(once, str)
    # No try starts later than `BRIEF` after the first break.
    assert broke[-1] - broke[0] <= copying.BRIEF + one_try


async def test_the_limit_of_a_stopped_application_holds_for_all_its_volumes(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(asyncio.get_running_loop(), "time", lambda: clock[0])
    sleep = asyncio.sleep

    async def pause(seconds):
        clock[0] += seconds
        await sleep(0)

    monkeypatch.setattr(asyncio, "sleep", pause)

    def volume(breaks):
        left = [None] * breaks

        async def once():
            if left:
                left.pop()
                raise copying.BrokenOff("gone")
            return True

        return once

    with copying.stopped():
        assert await copying.persist(volume(1), str)
        clock[0] += copying.BRIEF
        with pytest.raises(copying.Interrupted):
            await copying.persist(volume(1), str)
    # Outside, and in the next stop, the wait begins anew.
    with copying.stopped():
        assert await copying.persist(volume(1), str)


async def test_the_copy_after_stopping_an_application_is_under_that_limit(monkeypatch):
    from test_backups import app, new_record, sides

    source, storage = sides([])
    seen = []

    async def pull(target, volume, src, out, into):
        seen.append((source.runner.up, copying._stop.get() is not None))
        return {"manifest": {"files": {}}, "bytes": 0}

    w = app()
    await backups.create(w, new_record(w), source, storage, pull)
    assert seen == [(True, False), (False, True)]


async def test_a_ticket_the_source_forgot_is_asked_for_again_when_another_node_receives(
    pair, monkeypatch
):
    """Node b receives (a backup): its refusal by the source reaches the leader as text."""
    tries = []

    async def pull_here(*args):
        tries.append(args)
        if len(tries) == 1:
            url = "https://host-a/cluster/volume/export"
            request = httpx.Request("POST", url)
            refused = httpx.Response(403, request=request)
            try:
                refused.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise copying.Incomplete(str(exc)) from exc
        return {"bytes": 1}

    monkeypatch.setattr(pair.b, "pull_volume_here", pull_here)
    done = await pair.a.pull_volume("node-b", "opstend-notes-db", "node-a", {}, {})
    assert done == {"bytes": 1}
    assert len(tries) == 2


@pytest.mark.parametrize("target", ["node-a", "node-b"])
async def test_the_command_that_mends_an_owner_arrives_whole_and_translated(
    pair, monkeypatch, tmp_path, target
):
    """A person runs it as root: cut short it is broken, and the container stays mounted."""
    monkeypatch.setattr(transfer, "LXC_ROOT", str(tmp_path))
    root = tmp_path / "9001" / "rootfs" / ("deep-" * 20) / "data"
    root.mkdir(parents=True)
    (root / ("n" * 240)).write_text("x")
    theirs = transfer.parse_idmap([f"0:{os.getuid() + 100000}:65536"])
    buffer = io.BytesIO()
    with pytest.raises(ValueError) as why:
        transfer.export(str(root), io.BytesIO(), theirs, strict=True)
    transfer.send_error(buffer, transfer.told(why.value))

    async def receiving(into, options, chunks, path=None):
        buffer.seek(0)
        (tmp_path / "into").mkdir(exist_ok=True)
        try:
            transfer.receive(str(tmp_path / "into"), buffer, [])
        except ValueError as exc:  # as `stream.import_stream` passes on the agent's line
            raise RuntimeError(f"ValueError: {exc}"[: transfer.PASSED_ON]) from exc

    if target == "node-a":
        monkeypatch.setattr(stream, "import_stream", receiving)
    else:  # what it raises there reaches the leader through its endpoint

        async def pull_here(*args):
            await receiving("", {}, None)

        monkeypatch.setattr(pair.b, "pull_volume_here", pull_here)
    source = "node-b" if target == "node-a" else "node-a"
    with pytest.raises(RuntimeError) as told:
        await pair.a.pull_volume(target, VOLUME, source, {"idmap": []}, dict(INTO))
    said = i18n.said(told.value, 100)
    commands = said.split("`")[1::2]
    assert commands[0] == "pct mount 9001" and commands[-1] == "pct unmount 9001"
    assert [c for c in commands if c.startswith("find ")] and all(
        c.endswith("{} +") for c in commands[1:-1]
    )
    german = i18n.render({"t": said.template, "p": said.params}, "de")
    assert german != str(said) and german.split("`")[1::2] == commands
