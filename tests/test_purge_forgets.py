"""Removing an application with its data also deletes its own secrets, wherever they are
held, and forgets the application; keeping its data keeps both. Applications removed with
their data by an earlier version are treated the same once."""

from datetime import UTC, datetime, timedelta

import pytest

from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.secrets import HELD_OUTSIDE, outside_path
from opstend.workloads import backup_ops, updates, upstream
from test_backup_purge import fleet  # noqa: F401 - the fixture
from test_backups import app

T0 = datetime(2026, 12, 1, tzinfo=UTC)


class Bao:
    """OpenBao as the vault sees it: what was deleted, and whether it answers."""

    def __init__(self) -> None:
        self.deleted: list[str] = []
        self.away = False

    def delete(self, path: str) -> None:
        if self.away:
            raise RuntimeError("OpenBao cannot be reached")
        self.deleted.append(path)


def secret(lab, secret_id: str, owner: str, held_outside: bool = False) -> None:
    if held_outside:
        doc = {"id": secret_id, "label": "x", "owner": owner, "held": HELD_OUTSIDE,
               "path": outside_path(secret_id, owner)}  # fmt: skip
    else:
        doc = lab.backend.vault.inside(secret_id, "value", label="x", owner=owner)
    lab.store.put("secret", secret_id, doc)


@pytest.fixture
def two(fleet):  # noqa: F811
    """notes, with a secret sealed here and one in OpenBao, and wiki beside it, one of
    whose secrets is even named like one of notes'."""
    # Every machine answers; the one that is away is another test (test_backup_purge).
    fleet.store.put("node", "node-c", fleet.store.get("node", "node-c") | {"state": "healthy"})
    bao = Bao()
    fleet.backend.vault.outside = lambda _owner: bao
    secret(fleet, "notes-password-0a0a0a0a", "workload/notes")
    secret(fleet, "notes-token-0b0b0b0b", "workload/notes", held_outside=True)
    secret(fleet, "wiki-password-0c0c0c0c", "workload/wiki", held_outside=True)
    secret(fleet, "notes-password-0d0d0d0d", "workload/wiki")
    wiki = app(id="wiki", name="Wiki")
    fleet.store.put("workload", "wiki", wiki)
    for kind in (updates.KIND, upstream.KIND):
        fleet.store.put(kind, "notes", {"id": "notes"})
        fleet.store.put(kind, "wiki", {"id": "wiki"})
    fleet.bao = bao
    return fleet


def ids(lab, kind: str) -> list[str]:
    return sorted(d["id"] for d in lab.store.list(kind))


async def round_(lab) -> None:
    await lab.backend.backup_ops().survey(set(), {}, 0.0)


WIKI_SECRETS = ["notes-password-0d0d0d0d", "wiki-password-0c0c0c0c"]


async def test_removing_with_its_data_deletes_its_secrets_and_forgets_it(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    # The job's later work may still read them: they go in the next round.
    assert two.store.get("workload", "notes")["state"] == "removed"
    assert "notes-password-0a0a0a0a" in ids(two, "secret")
    await round_(two)
    assert two.bao.deleted == [outside_path("notes-token-0b0b0b0b", "workload/notes")]
    assert ids(two, "secret") == WIKI_SECRETS, "the other application keeps all of its own"
    assert two.store.get("workload", "notes") is None
    assert ids(two, updates.KIND) == ["wiki"] and ids(two, upstream.KIND) == ["wiki"]
    assert two.store.get("workload", "wiki") is not None
    assert two.store.list(backup_ops.PURGE) == []


async def test_survey_waits_for_the_rest_of_the_removal_job(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    await two.backend.backup_ops().survey({"workload/notes"}, {}, 0.0)
    assert two.store.get("workload", "notes")["state"] == "removed"
    assert two.store.get("secret", "notes-token-0b0b0b0b") is not None
    assert two.bao.deleted == []
    await round_(two)
    assert two.store.get("workload", "notes") is None


async def test_a_node_that_left_the_fleet_no_longer_blocks_the_purge(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    node = two.store.get("node", "node-c")
    two.store.put("node", "node-c", {**node, "state": "left"})
    purge = two.store.get(backup_ops.PURGE, "notes")
    two.store.put(backup_ops.PURGE, "notes", {**purge, "pending": ["node-c"]})
    await round_(two)
    assert two.store.get("workload", "notes") is None


async def test_purging_a_sandbox_keeps_a_secret_its_promotion_uses(two):
    shared = "notes-sbx-password-0f0f0f0f"
    secret(two, shared, "workload/notes-sbx", held_outside=True)
    source = app(id="notes-sbx", name="Sandbox")
    source.secrets = {"PASSWORD": shared}
    two.store.put("workload", source.id, source)
    prod = app()
    prod.secrets = source.secrets
    two.store.put("workload", prod.id, prod)

    await two.backend.call("workload.remove", {"workload": source.id, "purge": True})
    await round_(two)
    assert two.store.get("workload", source.id) is None
    assert shared in ids(two, "secret")
    assert two.bao.deleted == []

    await two.backend.call("workload.remove", {"workload": prod.id, "purge": True})
    await round_(two)
    assert shared not in ids(two, "secret")
    assert outside_path(shared, "workload/notes-sbx") in two.bao.deleted


async def test_a_secret_openbao_cannot_delete_yet_waits_and_so_does_the_record(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    two.bao.away = True
    await round_(two)
    assert ids(two, "secret") == sorted(["notes-token-0b0b0b0b", *WIKI_SECRETS])
    assert two.store.get(backup_ops.PURGE, "notes")["secrets"] == ["notes-token-0b0b0b0b"]
    assert two.store.get("workload", "notes")["state"] == "removed", "not forgotten yet"
    two.bao.away = False
    await round_(two)
    assert ids(two, "secret") == WIKI_SECRETS
    assert two.store.get("workload", "notes") is None


async def test_removing_and_keeping_its_data_keeps_its_secrets_and_its_record(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": False})
    await round_(two)
    await round_(two)
    assert len(ids(two, "secret")) == 4 and two.bao.deleted == []
    assert two.store.get("workload", "notes")["state"] == "removed", "it can be restored"
    assert ids(two, updates.KIND) == ["notes", "wiki"]


async def test_an_application_installed_again_under_the_same_name_stays(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    again = app()  # installed again before the next round, with a new secret
    two.store.put("workload", "notes", again)
    secret(two, "notes-password-0e0e0e0e", "workload/notes")
    await round_(two)
    assert "notes-password-0a0a0a0a" not in ids(two, "secret"), "the old ones go"
    assert "notes-password-0e0e0e0e" in ids(two, "secret"), "the new one stays"
    assert two.store.get("workload", "notes")["state"] == "running"
    assert two.store.list(backup_ops.PURGE) == []


def removal(workload: str, purge: bool, when: datetime) -> Job:
    step = Step(action="workload.remove", params={"workload": workload, "purge": purge},
                state=StepState.DONE, finished_at=when)  # fmt: skip
    return Job(title="x", category="deploy", target=f"workload/{workload}",
               state=JobState.SUCCEEDED, steps=[step], updated_at=when)  # fmt: skip


async def test_applications_removed_with_their_data_before_are_treated_the_same_once(two):
    # As an earlier version left them: removed, records, secrets and backups still there.
    for workload_id in ("notes", "wiki"):
        doc = two.store.get("workload", workload_id) | {"state": "removed", "has_data": False}
        two.store.put("workload", workload_id, doc)
    two.store.put("job", "j1", removal("notes", True, T0))
    # wiki was removed with its data once, installed again, then removed keeping it.
    two.store.put("job", "j2", removal("wiki", True, T0))
    two.store.put("job", "j3", removal("wiki", False, T0 + timedelta(days=1)))
    ops = two.backend.backup_ops()
    assert await ops.adopt_purges({"workload/notes"}) == [], "a job works on it: later"
    assert await ops.adopt_purges(set()) == ["notes"]
    assert two.store.list("backup") == [], "its backup records went with it"
    await round_(two)
    assert two.store.get("workload", "notes") is None
    assert ids(two, "secret") == WIKI_SECRETS
    assert two.store.get("workload", "wiki")["state"] == "removed"
    assert await ops.adopt_purges(set()) == [], "once is enough"


async def test_a_leader_of_the_previous_version_leaves_nothing_behind(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    doc = two.store.get(backup_ops.PURGE, "notes")
    # What the previous version reads of it is unchanged: the machines and the volumes.
    assert isinstance(doc["pending"], list) and isinstance(doc["volumes"], list)
    assert all(isinstance(x, str) for x in doc["pending"] + doc["volumes"])
    # That version finished the backups and dropped the record, knowing nothing of the
    # rest. A leader of this version, once it starts, finishes the job.
    two.store.delete(backup_ops.PURGE, "notes")
    two.store.put("job", "j1", removal("notes", True, T0))
    await two.backend.backup_ops().adopt_purges(set())
    await round_(two)
    assert two.store.get("workload", "notes") is None
    assert ids(two, "secret") == WIKI_SECRETS


async def test_backups_a_person_kept_are_not_taken_for_an_old_removal(two):
    """Deleting the data but not the backups is a purge too: a later round must not read
    its job as one from before removing deleted the backups."""
    doc = two.store.get("workload", "notes") | {"state": "removed", "has_data": False}
    two.store.put("workload", "notes", doc)
    job = removal("notes", True, T0)
    job.steps[0].params["backups"] = False
    two.store.put("job", "j1", job)
    before = (ids(two, "backup"), ids(two, "secret"))
    assert await two.backend.backup_ops().adopt_purges(set()) == []
    await round_(two)
    assert (ids(two, "backup"), ids(two, "secret")) == before
    assert two.store.get("workload", "notes") is not None


async def test_a_wanted_name_is_cleared_at_once_and_only_that_one(two):
    """The name is asked for again before the watch looked (#1030)."""
    await two.backend.call("workload.remove", {"workload": "notes", "purge": True})
    two.store.put(backup_ops.PURGE, "wiki", {"id": "wiki", "pending": [], "secrets": []})
    await two.backend.backup_ops().finish_purges(name="notes")
    assert two.store.get("workload", "notes") is None
    assert ids(two, "secret") == WIKI_SECRETS
    assert [d["id"] for d in two.store.list(backup_ops.PURGE)] == ["wiki"]


async def test_data_kept_by_removing_an_application_is_never_cleared_with_it(two):
    await two.backend.call("workload.remove", {"workload": "notes", "purge": False})
    before = (ids(two, "secret"), {n: d.files() for n, d in two.disks.items()})
    await two.backend.backup_ops().finish_purges(name="notes")
    assert (ids(two, "secret"), {n: d.files() for n, d in two.disks.items()}) == before
    assert two.store.get("workload", "notes")["state"] == "removed"
    assert two.bao.deleted == []
