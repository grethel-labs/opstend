"""The secrets of a sandbox taken into operation are filed under the application (#878)."""

from datetime import UTC, datetime, timedelta

import pytest

from opstend import openbao, secretstore
from opstend.core.jobs import Job, JobState
from opstend.secrets import HELD_OUTSIDE
from opstend.workloads import config_view, manager, refile
from opstend.workloads.backups import KIND as BACKUPS
from opstend.workloads.models import Workload, promote, sandbox_from
from test_openbao import bao, managed, rt  # noqa: F401

SID = "reader-sbx-token-1"
OLD = f"apps/reader-sbx/{SID}"
NEW = f"apps/reader/{SID}"


@pytest.fixture(autouse=True)
def certificates(monkeypatch):
    monkeypatch.setattr(secretstore, "cluster_ca", lambda _: "-----CA-----")


def a_workload(rt, **change):  # noqa: F811
    base = next(Workload.model_validate(d) for d in rt.store.list("workload"))
    return base.model_copy(update={"id": "reader", "name": "Reader", "secrets": {}, **change})


def sandbox(rt):  # noqa: F811
    """A sandbox of a new application with one secret of its own."""
    out = sandbox_from(a_workload(rt))
    out.sandbox_of = None
    out.secrets = {"TOKEN": SID}
    out.host_id = "linux:a"
    out.state = "testing"
    doc = rt.vault.seal(SID, "kept", label="Reader (Sandbox): token", owner="workload/reader-sbx")
    rt.store.put("secret", SID, doc)
    rt.store.put("workload", out.id, out.model_dump(mode="json"))
    return out


def taken(rt, state="running"):  # noqa: F811
    """That sandbox taken into operation: the application holds its secret, it is gone."""
    box = sandbox(rt)
    app = promote(box).model_copy(update={"state": state, "host_id": "linux:a"})
    rt.store.put("workload", app.id, app.model_dump(mode="json"))
    rt.store.put(
        "workload", box.id, {**box.model_dump(mode="json"), "state": "removed", "has_data": False}
    )
    return app


async def openbao_in_use(rt):  # noqa: F811
    await managed(rt)
    await secretstore.move(rt, "openbao")
    rt.store.put("node", "node-a", {"id": "node-a", "name": "a", "host_id": "linux:a",
                                    "address": "10.0.0.1", "state": "healthy",
                                    "features": [refile.FEATURE]})  # fmt: skip


def node_read(rt, path):  # noqa: F811
    assert secretstore.sync_nodes(rt) == ""
    return openbao.as_node("https://10.0.0.5:8200", "", "node-a", "c", "k").read(path)


def later(minutes=20):
    return datetime.now(UTC) + timedelta(minutes=minutes)


async def test_the_node_of_the_application_can_read_its_secret_after_the_take_over(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    app = taken(rt)
    with pytest.raises(openbao.Unavailable, match="403"):  # filed under the sandbox
        node_read(rt, rt.store.get("secret", SID)["path"])
    await refile.refile(rt)
    doc = rt.store.get("secret", SID)
    assert (doc["owner"], doc["path"]) == ("workload/reader", NEW)
    assert doc["label"] == "Reader: token"
    assert node_read(rt, doc["path"]) == "kept"
    assert config_view.path_of(app) + SID == f"opstend/{doc['path']}"
    assert rt.store.get("workload", "reader")["secrets"] == {"TOKEN": SID}


async def test_the_old_place_goes_only_in_a_later_round(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    await refile.refile(rt)
    client = secretstore.client(rt)
    assert client.exists(OLD) and client.exists(NEW)
    await refile.refile(rt)
    assert client.exists(OLD)
    await refile.refile(rt, now=later())
    assert client.exists(NEW) and not client.exists(OLD)
    assert rt.store.get("secret", SID)["was"] == OLD  # kept: the way back from a restore


async def test_openbao_restored_to_before_the_move_is_healed(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    await refile.refile(rt)
    client = secretstore.client(rt)
    await refile.refile(rt, now=later())
    # A backup from before: the value is at the old place only.
    client.write(OLD, "kept")
    client.delete(NEW)
    await refile.refile(rt, now=later(40))
    assert client.read(NEW) == "kept"
    await refile.refile(rt, now=later(60))
    assert not client.exists(OLD)


@pytest.mark.parametrize("state", ["failed", "draft"])
async def test_a_take_over_that_did_not_succeed_leaves_everything(rt, bao, state):  # noqa: F811
    await openbao_in_use(rt)
    box = sandbox(rt)
    app = promote(box).model_copy(update={"state": state})
    rt.store.put("workload", app.id, app.model_dump(mode="json"))
    before = rt.store.get("secret", SID)
    await refile.refile(rt)
    assert rt.store.get("secret", SID) == before and not secretstore.client(rt).exists(NEW)


@pytest.mark.parametrize("state", [JobState.SCHEDULED, JobState.RUNNING, JobState.VERIFYING])
async def test_a_job_of_the_application_or_its_sandbox_is_waited_for(rt, bao, state):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    job = Job(title="x", category="deploy", target="workload/reader-sbx", steps=[],
              requested_by="ada", state=state)  # fmt: skip
    rt.store.put("job", job.id, job.model_dump(mode="json"))
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader-sbx"


async def test_a_change_during_the_copy_waits_for_the_next_round(rt, bao, monkeypatch):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    client = secretstore.client(rt)
    read, reads = client.read, []

    def rotating(path):
        value = read(path)
        reads.append(path)
        if path == OLD and reads.count(OLD) == 2:  # looked at again before the switch
            return "rotated"
        return value

    monkeypatch.setattr(client, "read", rotating)
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader-sbx"
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader"


async def test_nothing_moves_while_a_node_is_older(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    old = {"id": "old", "name": "old", "address": "10.0.0.9", "state": "healthy", "features": []}
    rt.store.put("node", "old", old)
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader-sbx"


async def test_without_openbao_only_the_owner_changes(rt):  # noqa: F811
    for node in rt.store.list("node"):
        rt.store.put("node", node["id"], {**node, "features": [refile.FEATURE]})
    taken(rt)
    before = rt.store.get("secret", SID)["sealed"]
    await refile.refile(rt)
    doc = rt.store.get("secret", SID)
    assert doc["owner"] == "workload/reader" and doc["sealed"] == before and "was" not in doc
    assert rt.vault.reveal(SID) == "kept"


async def test_a_secret_that_only_a_backup_still_names_moves_too(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    app = taken(rt)
    old = app.model_dump(mode="json")
    rt.store.put(
        "workload", "reader", app.model_copy(update={"secrets": {}}).model_dump(mode="json")
    )
    rt.store.put(BACKUPS, "b1", {"id": "b1", "workload_id": "reader", "workload": old})
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader"


async def test_a_second_sandbox_of_the_same_name_keeps_its_own(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    other = rt.store.get("workload", "reader-sbx")
    doc = rt.vault.seal("reader-sbx-token-2", "other", label="Reader (Sandbox): token",
                        owner="workload/reader-sbx")  # fmt: skip
    rt.store.put("secret", doc["id"], doc)
    rt.store.put("workload", "reader-sbx", {**other, "state": "testing",
                                            "secrets": {"TOKEN": doc["id"]}})  # fmt: skip
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader"
    assert rt.store.get("secret", doc["id"])["owner"] == "workload/reader-sbx"


async def test_removing_the_application_takes_both_places(rt, bao):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    await refile.refile(rt)
    rt.vault.discard(SID)
    client = secretstore.client(rt)
    assert not client.exists(OLD) and not client.exists(NEW)
    assert rt.store.get("secret", SID)["held"] == HELD_OUTSIDE


@pytest.mark.parametrize("gone", [True, False])
def test_a_node_that_cannot_read_yet_says_why(rt, gone):  # noqa: F811
    held = {"owner": "workload/reader-sbx"}
    if not gone:
        sandbox(rt)
    why = manager._still_moving(rt.store, held)
    assert bool(why) == gone
    assert not manager._still_moving(rt.store, {"owner": "workload/reader"})


def unread_backups(rt, monkeypatch):  # noqa: F811
    read = rt.store.list
    seen = []

    def watched(kind):
        seen.append(kind)
        return read(kind)

    monkeypatch.setattr(rt.store, "list", watched)
    return lambda: BACKUPS not in seen


@pytest.mark.parametrize("case", ["no sandbox secret", "a live sandbox's own"])
async def test_backups_are_not_read_when_nothing_can_wait(rt, monkeypatch, case):  # noqa: F811
    for node in rt.store.list("node"):
        rt.store.put("node", node["id"], {**node, "features": [refile.FEATURE]})
    if case == "a live sandbox's own":
        sandbox(rt)
    unread = unread_backups(rt, monkeypatch)
    await refile.refile(rt)
    assert unread()


async def test_backups_are_read_once_for_a_secret_nothing_names(rt, monkeypatch):  # noqa: F811
    for node in rt.store.list("node"):
        rt.store.put("node", node["id"], {**node, "features": [refile.FEATURE]})
    app = taken(rt)
    rt.store.put("workload", app.id, app.model_copy(update={"secrets": {}}).model_dump(mode="json"))
    await refile.refile(rt)
    unread = unread_backups(rt, monkeypatch)
    await refile.refile(rt)
    assert unread()


async def test_a_problem_that_went_away_is_said_again_when_it_returns(rt, bao, monkeypatch, caplog):  # noqa: F811
    await openbao_in_use(rt)
    taken(rt)
    client = secretstore.client(rt)
    write = client.write

    def broken(path, value):
        raise openbao.Unavailable("down")

    monkeypatch.setattr(client, "write", broken)
    await refile.refile(rt)
    await refile.refile(rt)
    assert caplog.text.count("taken over from a sandbox waits") == 1
    monkeypatch.setattr(client, "write", write)
    await refile.refile(rt)
    assert not rt.refile_problems

    taken(rt)  # the same again
    monkeypatch.setattr(client, "write", broken)
    await refile.refile(rt)
    assert caplog.text.count("taken over from a sandbox waits") == 2


async def test_a_value_stored_before_its_record_names_it_still_moves(rt, bao):  # noqa: F811
    """A round sees a sandbox's new value while neither record names it yet; the sandbox
    is then taken into operation with it."""
    await openbao_in_use(rt)
    app = a_workload(rt, state="running", host_id="linux:a")
    rt.store.put("workload", app.id, app.model_dump(mode="json"))
    doc = rt.vault.seal(SID, "kept", label="Reader (Sandbox): token", owner="workload/reader-sbx")
    rt.store.put("secret", SID, doc)
    await refile.refile(rt)
    assert SID in rt.refile_unnamed
    held = app.model_copy(update={"secrets": {"TOKEN": SID}})
    rt.store.put("workload", app.id, held.model_dump(mode="json"))
    await refile.refile(rt)
    assert rt.store.get("secret", SID)["owner"] == "workload/reader"
