"""A restore test of an application with large downloads (volumes left out of backups,
such as the models of an AI engine). Found in the lab: the test of an engine tried to
copy 36 GB of models beside the application, the copy ran out of room, and all the test
said was "[Errno 104] Connection reset by peer".

The test now measures first. Downloads that fit are copied as before; downloads that do
not are never copied: the backup's data is restored and checked, the application is not
started, and the test says exactly that. The application in operation is not touched.
"""

import asyncio
import getpass
import json
import os
import re
import sys

import pytest

from opstend.adapters.runner import Result
from opstend.agent import Agent, check
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, Job, JobState, Step
from opstend.core.models import NodeState
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.selfmanage import backups as plans
from opstend.workloads import stream, transfer
from opstend.workloads.backups import VolumeCopy
from test_app_updates import NEW, Updating
from test_backups import BID, app, cluster, new_record, operations, sides
from test_rehearsal import allowlisted, updating

GB = 1_000_000_000


class Measured(Updating):
    """A host that answers how much a cache holds and how much room is left beside it."""

    def __init__(self, log, name, cache_bytes, free, keep=2 * GB, room_fails=False):
        super().__init__(log, name)
        self.cache_bytes, self.free, self.keep = cache_bytes, free, keep
        self.room_fails = room_fails
        self.asked: list[dict] = []

    async def run(self, argv, **kw):
        if argv[1:] == ["volume-room"]:
            self.asked.append(json.loads(kw["input_data"]))
            self.log.append("a: measure")
            if self.room_fails:
                return Result(argv, 1, "", "boom")
            answer = {"bytes": self.cache_bytes, "files": 3, "free": self.free, "keep": self.keep}
            return Result(argv, 0, json.dumps(answer) + "\n", "")
        return await super().run(argv, **kw)


def restore_test_on(monkeypatch, runner, pull_fails=False):
    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    log: list[str] = runner.log
    store = cluster(
        ("a", "home", NodeState.HEALTHY, False), ("b", "home", NodeState.HEALTHY, False)
    )
    w = allowlisted()
    store.put("workload", w.id, w)
    record = new_record(w)
    record.state = "complete"
    record.volumes = [VolumeCopy(volume="opstend-notes-db", name="db", files=12, bytes=3_400_000)]
    store.put("backup", record.id, record)
    source, storage = sides(log)
    source.runner = runner
    copied: list[str] = []

    async def pull(target, volume, source_node, out, into):
        if pull_fails and volume == "opstend-notes-cache":
            raise RuntimeError("not enough free space: 1.0 GB free, 2.0 GB must stay free")
        copied.append(f"{volume} -> {into.get('into')}")
        return {"manifest": {"files": {}}, "bytes": 3_400_000, "files": 12}

    return log, copied, store, record, operations(log, store, source, storage, pull)


async def test_downloads_that_do_not_fit_are_not_copied_and_the_application_not_started(
    monkeypatch,
):
    runner = Measured([], "a", cache_bytes=36 * GB, free=20 * GB)
    log, copied, store, record, ops = restore_test_on(monkeypatch, runner)
    result = await ops.restore_test("notes", record.id)
    # The sandbox's own cache volume is measured against the application's.
    # Too little room is measured a second time before the download is left out.
    assert runner.asked == 2 * [
        {"source": "opstend-notes-cache", "target": f"opstend-vfy-{BID}-cache"}
    ]
    assert copied == [f"backup:notes/{BID}/opstend-notes-db -> opstend-vfy-{BID}-db"]
    assert not any(f"podman start vfy-{BID}" in x for x in log), "never started"
    # Nothing of the sandbox stays, and the application in operation was not touched.
    assert f"a: podman volume rm -f opstend-vfy-{BID}-cache" in log
    assert not any(" notes-" in x and (" rm " in x or " stop " in x) for x in log)
    # What it verified and what it left out, in the job and in the backup.
    assert result["started"] is False
    assert result["restored"] == [{"volume": "db", "files": 12, "bytes": 3_400_000}]
    for left in result["not_staged"]:  # the time of day is the only part not fixed
        left["reason"] = re.sub(r"\d\d:\d\d:\d\d", "TIME", left["reason"])
    assert result["not_staged"] == [
        {
            "volume": "cache",
            "bytes": 36 * GB,
            "reason": "A copy needs 36.0 GB; the host has 20.0 GB free and keeps 2.0 GB of "
            "that for its applications. Measured at TIME UTC on "
            f"opstend-vfy-{BID}-cache; a few seconds before, 20.0 GB were free.",
        }
    ]
    test = store.get("backup", record.id)["restore_test"]
    assert test["ok"] is True and test["not_staged"] == ["cache"]
    assert test["detail"] == result["note"]
    assert "db (3.4 MB)" in test["detail"] and "cache (36.0 GB)" in test["detail"]
    assert "not started" in test["detail"]
    assert store.get("backup", record.id)["sandbox"] is None


async def test_downloads_that_fit_are_copied_and_the_application_started(monkeypatch):
    runner = Measured([], "a", cache_bytes=1 * GB, free=20 * GB)
    log, copied, store, record, ops = restore_test_on(monkeypatch, runner)
    result = await ops.restore_test("notes", record.id)
    assert f"opstend-notes-cache -> opstend-vfy-{BID}-cache" in copied
    assert any(f"podman start vfy-{BID}" in x for x in log)
    assert result["started"] is True and result["not_staged"] == []
    assert result["staged"] == ["cache"]
    test = store.get("backup", record.id)["restore_test"]
    assert test["ok"] is True and test["not_staged"] == []


class Filled(Measured):
    """Its disk is full for one moment: something set aside more than there is and gave up."""

    def __init__(self, log, later, **measured):
        super().__init__(log, "a", **measured)
        self.later = later

    async def run(self, argv, **kw):
        result = await super().run(argv, **kw)
        if argv[1:] == ["volume-room"]:
            self.free = self.later
        return result


async def test_a_disk_that_was_full_for_a_moment_leaves_no_copy_out(monkeypatch):
    runner = Filled([], 20 * GB, cache_bytes=1 * GB, free=0)
    *_, record, ops = restore_test_on(monkeypatch, runner)
    result = await ops.restore_test("notes", record.id)
    assert len(runner.asked) == 2 and result["staged"] == ["cache"]


async def test_a_copy_left_out_says_what_was_measured_twice_and_where(monkeypatch):
    runner = Filled([], 1 * GB, cache_bytes=36 * GB, free=0)
    *_, record, ops = restore_test_on(monkeypatch, runner)
    result = await ops.restore_test("notes", record.id)
    reason = result["not_staged"][0]["reason"]
    assert "1.0 GB free" in reason and "0.0 MB" in reason
    assert re.search(r"Measured at \d\d:\d\d:\d\d UTC", reason)


async def test_a_copy_that_breaks_off_is_reported_with_its_cause_not_as_a_failed_restore(
    monkeypatch,
):
    runner = Measured([], "a", cache_bytes=1 * GB, free=20 * GB)
    log, _copied, store, record, ops = restore_test_on(monkeypatch, runner, pull_fails=True)
    result = await ops.restore_test("notes", record.id)
    assert result["started"] is False
    assert result["not_staged"][0]["volume"] == "cache"
    assert "not enough free space" in result["not_staged"][0]["reason"]
    assert not any(f"podman start vfy-{BID}" in x for x in log)
    assert store.get("backup", record.id)["restore_test"]["ok"] is True


async def test_without_a_measurement_the_copy_still_keeps_the_hosts_room(monkeypatch):
    runner = Measured([], "a", cache_bytes=0, free=0, room_fails=True)
    _log, copied, _store, record, ops = restore_test_on(monkeypatch, runner)
    result = await ops.restore_test("notes", record.id)
    # Tried as before: the import itself stops before the disk gets too full.
    assert f"opstend-notes-cache -> opstend-vfy-{BID}-cache" in copied
    assert result["started"] is True


async def test_an_update_is_not_tried_without_its_downloads(monkeypatch):
    """An update must be tried with what the application really has: without room for
    its downloads it is not carried out, and the reason says why."""
    log: list[str] = []
    runner = Measured(log, "a", cache_bytes=36 * GB, free=20 * GB)
    _log, copied, _said, store, ops = updating(monkeypatch, allowlisted(), runner=runner)
    with pytest.raises(RuntimeError, match=r"A copy needs 36\.0 GB"):
        await ops.update("notes", {"web": NEW})
    assert not [c for c in copied if c[0] == "opstend-notes-cache"]
    assert store.get("workload", "notes")["services"][1]["image"] != NEW


def test_a_partial_test_needs_nobody_and_the_next_backup_is_tested_in_time():
    from datetime import UTC, datetime, timedelta

    from opstend.workloads.backups import Backup, RestoreTest

    now = datetime(2026, 12, 12, 12, tzinfo=UTC)
    w = app()
    w.backup.test_every_days = 3
    tested = Backup(
        id="aaaaaaaaaaaa", workload_id="notes", name="Notes", host_id="linux:a",
        stored_on="linux:b", node_id="node-b", state="complete",
        created_at=now - timedelta(days=4), workload=w.model_dump(mode="json"),
        restore_test=RestoreTest(ok=True, not_staged=["cache"], at=now - timedelta(days=4)),
    )  # fmt: skip
    newer = tested.model_copy(
        update={"id": "bbbbbbbbbbbb", "created_at": now, "restore_test": None}
    )
    proposals = plans._tests(w, [newer, tested], now, lambda _i: "Notes")
    assert [p.steps[0].action for p in proposals] == ["workload.verify_backup"]
    assert not any(p.urgent for p in proposals)


# --- the job says what the step left out ----------------------------------------------------


async def test_a_step_that_did_less_says_so_in_its_job():
    async def partial(params, ctx):
        return {"note": tr("The data came back complete ({restored}).", restored="db")}

    async def readback(params, ctx, result):
        return True

    registry = ActionRegistry()
    registry.register(FunctionAction("t.partial", "x", describe=lambda p: "x", execute=partial,
                                     check=readback))  # fmt: skip
    engine = Engine(Store(), AuditLog(), registry)
    job = await engine.preview(Job(title="t", category="x", target="workload/notes",
                                   steps=[Step(action="t.partial")]), auto_approve=True)  # fmt: skip
    job = await engine.run(job.id)
    assert job.state == JobState.SUCCEEDED and job.steps[0].state == "done"
    assert job.message == "The data came back complete (db)."
    assert job.i18n["message"]["t"] == "The data came back complete ({restored})."


# --- measuring on the host (root) -------------------------------------------------------------


def test_the_host_measures_a_volume_and_the_room_beside_another(tmp_path, monkeypatch):
    source, target = tmp_path / "source", tmp_path / "target"
    (source / "sub").mkdir(parents=True)
    target.mkdir()
    (source / "model.gguf").write_bytes(b"x" * 5000)
    (source / "sub" / "part").write_bytes(b"y" * 700)
    (source / "elsewhere").symlink_to("/etc/hostname")  # never followed nor counted
    found = transfer.room(str(source), str(target))
    assert (found["bytes"], found["files"]) == (5700, 2)
    info = os.statvfs(target)
    assert found["free"] <= info.f_bavail * info.f_frsize + 10**7
    assert found["keep"] >= transfer.KEEP_FREE_BYTES


def test_the_host_measures_only_opstend_volumes(monkeypatch, capsys):
    import io

    for bad in ({"source": "../etc", "target": "opstend-x-a"},
                {"source": "opstend-x-a", "target": "/"},
                {"source": "backup:notes/0123456789ab/opstend-x-a", "target": "opstend-x-a"}):  # fmt: skip
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(bad).encode())))
        with pytest.raises(ValueError):
            transfer.cli_room()


def test_the_agent_measures_with_nothing_but_the_fixed_command():
    check(["/opt/opstend/current/bin/opstend", "volume-room"])
    with pytest.raises(PermissionError):
        check(["opstend", "volume-room", "/etc"])


# --- a copy that runs out of room says so -----------------------------------------------------


async def test_an_import_that_stops_reports_its_own_error_not_a_reset_connection(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    # Larger than what the socket buffers hold, so the sender is still writing.
    (src / "model.gguf").write_bytes(os.urandom(24_000_000))
    helper = tmp_path / "volume.py"
    helper.write_text(
        "import sys\n"
        "from opstend.workloads import transfer\n"
        "direction, root = sys.argv[1], sys.argv[2]\n"
        "transfer.volume_path = lambda name, create=False, **_: root\n"
        "transfer.KEEP_FREE_BYTES = 10**18\n"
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
        with pytest.raises(RuntimeError, match="not enough free space"):
            await stream.import_stream(
                "opstend-x-data", {"keep_free": True}, chunks, tmp_path / "b.sock"
            )
    finally:
        for server in servers:
            server.close()
