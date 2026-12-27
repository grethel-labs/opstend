import asyncio
import io
import json
import os
import stat
import tarfile

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.core import inflight
from opstend.workloads import copying, move, transfer
from opstend.workloads.address import Request, lan_address
from opstend.workloads.models import Workload
from opstend.workloads.plan import container_names, podman_plan, removal_plan


def copy(source, target, source_map=(), target_map=(), previous=None):
    stream = io.BytesIO()
    transfer.export(str(source), stream, list(source_map), previous)
    stream.seek(0)
    return transfer.receive(str(target), stream, list(target_map), chown=False)


def test_two_pass_copy_sends_only_changes_and_removes_deleted_files(tmp_path):
    src, dst = tmp_path / "a", tmp_path / "b"
    (src / "data").mkdir(parents=True)
    dst.mkdir()
    (src / "data" / "db").write_bytes(b"x" * 100_000)
    (src / "data" / "gone").write_text("old")
    (src / "link").symlink_to("data/db")
    os.chmod(src / "data" / "db", 0o700)
    old = 1_600_000_000_000_000_000
    for path in (src / "data" / "db", src / "data" / "gone"):
        os.utime(path, ns=(old, old))
    (dst / "stale").write_text("left over from an earlier move")

    first = copy(src, dst)
    assert (dst / "data" / "db").read_bytes() == b"x" * 100_000
    assert stat.S_IMODE((dst / "data" / "db").stat().st_mode) == 0o700
    assert os.readlink(dst / "link") == "data/db"
    assert (dst / "data" / "db").stat().st_mtime_ns == old
    assert not (dst / "stale").exists()

    (src / "data" / "gone").unlink()
    (src / "data" / "new").write_text("written while moving")
    second = copy(src, dst, previous=first["manifest"])
    assert second["bytes"] == len("written while moving")  # the unchanged database is not sent
    assert not (dst / "data" / "gone").exists()
    assert (dst / "data" / "new").read_text() == "written while moving"
    assert (dst / "data" / "db").stat().st_size == 100_000


def test_ownership_follows_the_target_user_namespace():
    here = transfer.parse_idmap(["0:2147483647:1884"])
    there = transfer.parse_idmap(["0:3000000000:1884"])
    inside = transfer.to_container(2147483647 + 1883, here)  # the mosquitto user in the lab
    assert inside == 1883 and transfer.to_host(inside, there) == 3000000000 + 1883
    assert transfer.to_container(0, here) == 0  # the volume root created by the host
    with pytest.raises(ValueError, match="does not exist"):
        transfer.to_host(5000, there)


def _tar(*members):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w|") as tar:
        for info, data in members:
            info.size = len(data) if data else 0
            tar.addfile(info, io.BytesIO(data) if data else None)
    stream.seek(0)
    return stream


def _entry(name, kind=tarfile.REGTYPE, link="", data=None):
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.mode = kind, link, 0o644
    return info, data


def _manifest(*names):
    body = json.dumps({"started": 0, "files": {n: [] for n in names}}).encode()
    return _entry(transfer.MANIFEST, data=body)


def test_a_copy_cannot_write_outside_the_volume(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    target = tmp_path / "volume"
    target.mkdir()
    for name in ("../evil", "/etc/evil", "a/../../evil"):
        with pytest.raises(ValueError, match="unsafe path"):
            transfer.receive(str(target), _tar(_entry(name, data=b"x")), [], chown=False)
    # A symlink that is already in the volume (or in the stream) is never followed.
    (target / "trap").symlink_to(outside)
    stream = _tar(
        _entry("escape", tarfile.SYMTYPE, str(outside)),
        _entry("escape/file", data=b"x"),
        _entry("trap/file", data=b"y"),
        _manifest("escape", "escape/file", "trap", "trap/file"),
    )
    transfer.receive(str(target), stream, [], chown=False)
    assert list(outside.iterdir()) == []
    assert (target / "trap" / "file").read_bytes() == b"y" and not (target / "trap").is_symlink()


def test_an_incomplete_copy_deletes_nothing(tmp_path):
    (tmp_path / "keep").write_text("important")
    with pytest.raises(ValueError, match="incomplete"):
        transfer.receive(str(tmp_path), _tar(_entry("new", data=b"x")), [], chown=False)
    assert (tmp_path / "keep").read_text() == "important"
    with pytest.raises(ValueError, match="not an OpsTend volume"):
        transfer.volume_path("../../etc")


def test_fixed_addresses_are_private_lan_addresses():
    assert lan_address("192.168.1.50/24") == "192.168.1.50/24"
    for bad in (
        "8.8.8.8/24",
        "192.168.1.0/24",
        "192.168.1.50",
        "127.0.0.2/8",
        "x/24",
        "10.0.0.1/32",
    ):
        with pytest.raises(ValueError):
            lan_address(bad)
    with pytest.raises(ValueError):
        Request.model_validate({"action": "add", "address": "192.168.1.5/24", "iface": "eth0"})


def workload(**extra):
    return Workload.model_validate(
        {
            "id": "mqtt",
            "name": "MQTT",
            "state": "running",
            "host_id": "linux:a",
            "services": [
                {
                    "name": "broker",
                    "image": "docker.io/library/eclipse-mosquitto:2",
                    "ports": [{"container": 1883, "exposure": "lan"}],
                    "volumes": [{"name": "data", "path": "/mosquitto/data"}],
                }
            ],
            "tests": [],
            **extra,
        }
    )


def test_a_prepared_target_is_created_but_not_started():
    w = workload(address="10.0.0.60/24")
    plan = podman_plan(w, w.bind("10.0.0.2"), [], start=False)
    assert not any(c.argv[:2] == ["podman", "run"] for c in plan)
    assert not any("service-address" in c.argv for c in plan), "the source still holds it"
    assert any("10.0.0.60:1883:1883/tcp" in c.argv for c in plan)
    assert container_names(w) == ["mqtt-broker", "mqtt-in-1883"]
    live = podman_plan(w, "10.0.0.2", [])
    assert any("service-address" in c.argv for c in live)
    assert any("service-address" in c.argv for c in removal_plan(w))


class Host(Runner):
    """A fake host that records commands and can fail on one of them."""

    def __init__(self, log, name, fail=""):
        super().__init__()
        self.log, self.name, self.fail = log, name, fail
        self.removed = False

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        line = " ".join(argv)
        if "service-address" in argv:
            line = f"address {json.loads(input_data)['action']}"
        self.log.append(f"{self.name}: {line}")
        if self.fail and self.fail in line:
            raise RuntimeError("boom")
        if argv[:2] == ["podman", "rm"]:
            self.removed = True
        out = ""
        if "IDMappings" in line:
            out = json.dumps({"UidMap": ["0:2147483647:1884"]})
        elif "State.Running" in line and not self.removed:
            out = "".join(f"{n}\ttrue\trunning\t0\t{{}}\t\n" for n in argv[4:])
        return Result(argv, 0, out, "")


async def run_move(fail=""):
    log: list[str] = []

    async def pull(target, volume, source, export, import_):
        log.append(
            f"copy {volume} {source}->{target} {'delta' if 'previous' in export else 'full'}"
        )
        return {"manifest": {"started": 1, "files": {}}, "bytes": 10}

    w = workload(address="10.0.0.60/24")
    moved = w.model_copy(update={"host_id": "linux:b"})
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b", fail))
    stats = await move.move(w, moved, source, target, [], {}, None, pull, settle=0)
    return log, stats


def position(log, text):
    return next(i for i, line in enumerate(log) if text in line)


async def test_the_service_runs_until_the_data_is_copied():
    log, stats = await run_move()
    assert (
        position(log, "node-a->node-b full")
        < position(log, "a: podman stop")
        < position(log, "node-a->node-b delta")
        < position(log, "a: address remove")
        < position(log, "b: address add")
        < position(log, "b: podman start mqtt-broker")
        < position(log, "a: podman rm")
    )
    assert "restart_s" in stats and "stop_s" in stats
    assert not any("a: podman volume rm" in line for line in log), "the source data is kept"


async def test_a_failed_move_goes_back_to_the_old_host():
    log: list[str] = []

    async def pull(*args):
        return {"manifest": {}, "bytes": 0}

    w = workload(address="10.0.0.60/24")
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b", "podman start mqtt-broker"))
    with pytest.raises(RuntimeError, match="runs on the old host again"):
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert position(log, "b: podman rm") < position(log, "a: address add")
    assert position(log, "a: address add") < position(log, "a: podman start mqtt-broker")


async def test_a_failed_move_does_not_claim_a_service_runs_that_does_not(monkeypatch):
    log: list[str] = []

    passes = []

    async def pull(*args):
        passes.append(1)
        if len(passes) == 2:  # the service is stopped for this one
            raise copying.Interrupted("the connection broke off")
        return {"manifest": {}, "bytes": 0}

    async def down(runner, names, **_kw):
        return list(names)

    monkeypatch.setattr(move, "_running", down)
    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    with pytest.raises(RuntimeError, match="was not seen running on the old host") as told:
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert "runs on the old host again" not in str(told.value)
    assert "the connection broke off" in str(told.value)


async def test_a_host_lost_for_the_last_copy_leaves_the_service_running_where_it_was():
    log: list[str] = []
    passes = []

    async def pull(*args):
        passes.append(copying._patience.get())
        if len(passes) == 2:  # the service is stopped for this one
            assert any(line.startswith("a: podman stop") for line in log)
            raise copying.Interrupted("the connection broke off")
        return {"manifest": {}, "bytes": 0}

    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    with pytest.raises(RuntimeError, match="runs on the old host again: the connection"):
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert passes == [copying.PATIENT, copying.BRIEF]
    assert position(log, "a: podman stop") < position(log, "a: podman start mqtt-broker")


class Counted(Host):
    """A host whose commands count to the job, as a real runner's do, and on which the
    job is ended once more during the first command of the way back."""

    again = False

    @inflight.counted
    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        if self.again:
            self.again = False
            asyncio.current_task().get_loop().call_soon(self.job.cancel)
            await asyncio.sleep(0)
        return await super().run(argv, check=check, input_data=input_data, timeout=timeout, env=env)


async def test_a_move_ended_during_the_last_copy_starts_the_application_again():
    log: list[str] = []
    passes = []
    commands = inflight.Commands()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Counted(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Counted(log, "b"))

    async def pull(*args):
        passes.append(1)
        if len(passes) == 2:  # the application is stopped: a person ends the job
            commands.stop = True
            target.runner.job, target.runner.again = job, True
            raise asyncio.CancelledError
        return {"manifest": {}, "bytes": 0}

    async def moving():
        inflight.CURRENT.set(commands)
        w = workload(address="10.0.0.60/24")
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)

    job = asyncio.create_task(moving())
    with pytest.raises(asyncio.CancelledError):
        await job
    assert position(log, "b: podman rm") < position(log, "a: podman start mqtt-broker")


async def test_the_agent_streams_a_volume_between_two_sockets(tmp_path, monkeypatch):
    """Export through one agent and import through another, as between two hosts."""
    import asyncio
    import getpass
    import sys

    from opstend.agent import Agent
    from opstend.workloads import stream

    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    (src / "state").write_bytes(os.urandom(3_000_000))
    helper = tmp_path / "volume.py"
    helper.write_text(
        "import sys\n"
        "from opstend.workloads import transfer\n"
        "direction, root = sys.argv[1], sys.argv[2]\n"
        "transfer.volume_path = lambda name, create=False, **_: root\n"
        "if direction == 'import':\n"
        "    original = transfer.receive\n"
        "    transfer.receive = lambda r, s, m, **kw: original(r, s, m, chown=False, **kw)\n"
        "sys.exit(getattr(transfer, 'cli_' + direction)('x'))\n"
    )

    class TestAgent(Agent):
        root = ""

        def volume_command(self, direction, volume):
            return [sys.executable, str(helper), direction, self.root]

    servers = []
    for name, root in (("a", src), ("b", dst)):
        agent = TestAgent(user=getpass.getuser(), path=tmp_path / f"{name}.sock")
        agent.root = str(root)
        servers.append(await asyncio.start_unix_server(agent.handle, path=str(agent.path)))
    try:
        chunks = stream.export_stream("opstend-x-data", {}, tmp_path / "a.sock")
        result = await stream.import_stream("opstend-x-data", {}, chunks, tmp_path / "b.sock")
        assert result["bytes"] == 3_000_000 and "state" in result["manifest"]["files"]
        assert (dst / "state").read_bytes() == (src / "state").read_bytes()
        # A broken source is reported, and the target keeps what it has.
        servers_root = tmp_path / "missing"
        agent = TestAgent(user=getpass.getuser(), path=tmp_path / "c.sock")
        agent.root = str(servers_root)
        servers.append(await asyncio.start_unix_server(agent.handle, path=str(agent.path)))
        broken = stream.export_stream("opstend-x-data", {}, tmp_path / "c.sock")
        with pytest.raises(RuntimeError):
            await stream.import_stream("opstend-x-data", {}, broken, tmp_path / "b.sock")
        assert (dst / "state").exists()
        with pytest.raises((RuntimeError, ConnectionError, OSError)):
            await stream.import_stream("../etc", {}, broken, tmp_path / "b.sock")
    finally:
        for server in servers:
            server.close()


async def test_checks_survive_a_deployment():
    """Regression (found in the lab): after the first deploy only results were kept."""
    from opstend.workloads import manager
    from opstend.workloads.catalog import load_builtin

    class Curl(Runner):
        async def run(self, argv, **kw):
            return Result(argv, 0, "\n200", "")

    kuma = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    kuma.tests = await manager.smoke_tests(kuma, Curl())
    again = await manager.smoke_tests(kuma, Curl())
    assert all(t["ok"] and "service" in t for t in again)
    kuma.tests = [{"name": "old", "ok": True, "detail": "200"}]
    manager.restore_checks(kuma, load_builtin())
    assert kuma.tests and "service" in kuma.tests[0]


async def test_a_stopped_application_stays_stopped_on_its_new_host():
    """Its containers there are created without `--restart=always`: a restart of the new
    host must not start what a person stopped."""
    log: list[str] = []

    async def pull(target, volume, source, export, import_):
        return {"manifest": {"started": 1, "files": {}}, "bytes": 10}

    w = workload(state="stopped", keep_stopped=True)
    moved = w.model_copy(update={"host_id": "linux:b"})
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    await move.move(w, moved, source, target, [], {}, None, pull, settle=0)
    created = [line for line in log if line.startswith("b: podman create")]
    assert created and all("--restart=no" in line for line in created)
    assert not any(line.startswith("b: podman start") for line in log)


async def test_the_last_copy_of_a_move_is_under_the_one_limit_of_a_stopped_application():
    log: list[str] = []
    seen = []

    async def pull(*args):
        stopped = any(line.startswith("a: podman stop") for line in log)
        seen.append((stopped, copying._stop.get() is not None))
        return {"manifest": {}, "bytes": 0}

    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert seen == [(False, False), (True, True)]


async def test_ending_a_move_that_is_done_comes_too_late():
    """The old containers are cleared away and the move is told as done: everything else
    would leave OpsTend saying the application is where it no longer is."""
    log: list[str] = []
    commands = inflight.Commands()

    class Ending(Host):
        @inflight.counted
        async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
            if argv[:2] == ["podman", "rm"]:
                commands.stop = True
                asyncio.get_running_loop().call_soon(job.cancel)
                await asyncio.sleep(0)
            return await super().run(argv, check=check, input_data=input_data)

    source = move.Side("linux:a", "node-a", "10.0.0.1", Ending(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))

    async def pull(*args):
        return {"manifest": {}, "bytes": 0}

    async def moving():
        inflight.CURRENT.set(commands)
        w = workload()
        return await move.move(w, w, source, target, [], {}, None, pull, settle=0)

    job = asyncio.create_task(moving())
    assert (await job)["volumes"] == 1
    assert any(line.startswith("a: podman rm") for line in log)


@pytest.mark.parametrize("to", ["linux:b", "linux:a"])
async def test_a_move_that_fails_before_making_anything_removes_nothing(monkeypatch, to):
    """The other host may hold data under these names from an earlier move; on the same
    host they are the application's own."""
    from opstend.workloads.backends.podman import PODMAN

    log: list[str] = []

    def refuse(*_args, **_kwargs):
        raise RuntimeError("no plan")

    async def pull(*_args):
        return {"manifest": {}, "bytes": 0}

    monkeypatch.setattr(type(PODMAN), "create_plan", refuse)
    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side(to, "node-b", "10.0.0.2", Host(log, "b"))
    with pytest.raises(RuntimeError, match="no plan"):
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert not any(" rm " in line or "rm -f" in line for line in log), log


async def test_a_move_says_when_it_touches_the_target_and_when_it_cannot_go_back():
    log: list[str] = []

    async def pull(*args):
        return {"manifest": {}, "bytes": 0}

    async def reached(phase):
        log.append(f"reached {phase}")

    w = workload()
    moved = w.model_copy(update={"host_id": "linux:b"})
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b"))
    await move.move(w, moved, source, target, [], {}, None, pull, settle=0, reached=reached)
    assert position(log, "reached down") < position(log, "b: podman")
    # Said before the first start: from then on the copy may have data of its own.
    assert position(log, "reached ran") < position(log, "b: podman start mqtt-broker")
    assert position(log, "b: podman start mqtt-broker") < position(log, "reached started")
    assert position(log, "reached started") < position(log, "a: podman rm")


async def test_no_restart_of_either_host_starts_a_second_copy_during_a_move():
    """podman-restart.service starts every container with the policy `always` at boot,
    also one only created or stopped by hand: neither side may have it while the other
    one is the application (#953)."""
    log, _stats = await run_move()
    created = [line for line in log if line.startswith("b: podman create")]
    assert created and all("--restart=no" in line for line in created)
    assert (
        position(log, "a: podman stop")
        < position(log, "a: podman update --restart=no mqtt-broker")
        # Before the start: an older Podman makes the containers again to change it.
        < position(log, "b: podman update --restart=always mqtt-broker")
        < position(log, "b: podman start mqtt-broker")
    )


async def test_a_failed_move_gives_the_old_host_its_restart_policy_back():
    log: list[str] = []

    async def pull(*args):
        return {"manifest": {}, "bytes": 0}

    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Host(log, "b", "podman start mqtt-broker"))
    with pytest.raises(RuntimeError, match="runs on the old host again"):
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert position(log, "a: podman update --restart=always mqtt-broker") < position(
        log, "a: podman start mqtt-broker"
    )


async def test_the_old_host_stays_down_while_a_started_copy_may_still_run():
    log: list[str] = []

    async def pull(*args):
        return {"manifest": {}, "bytes": 0}

    class Stays(Host):
        async def run(self, argv, **kw):
            if argv[:2] == ["podman", "rm"]:
                raise RuntimeError("the machine is gone")
            if argv[:2] == ["podman", "start"]:
                raise RuntimeError("the machine is gone")
            return await super().run(argv, **kw)

    w = workload()
    source = move.Side("linux:a", "node-a", "10.0.0.1", Host(log, "a"))
    target = move.Side("linux:b", "node-b", "10.0.0.2", Stays(log, "b"))
    with pytest.raises(move.StillThere):
        await move.move(w, w, source, target, [], {}, None, pull, settle=0)
    assert not any(line.startswith("a: podman start") for line in log), log
