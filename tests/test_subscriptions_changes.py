"""A changed source reaches applications only through jobs (subscriptions.changes): who a
change can reach, one job per application whose values differ, the read of the password
manager every quarter hour. Values here are made up and never real credentials."""

# ruff: noqa: F811 - the fixtures imported from other tests are used as arguments

from types import SimpleNamespace

import pytest

from opstend.subscriptions import changes, vault
from opstend.subscriptions.vault import job as vault_job
from opstend.subscriptions.vault.snapshot import SyncResult, VaultStatus
from opstend.workloads import configure
from test_openbao import rt  # noqa: F401 - the fixture
from test_vault_job import approved, body, ready  # noqa: F401 - the fixtures
from test_vault_snapshot import bao  # noqa: F401 - the fixture

APPS = {
    "jelly": {"tmdb": "household", "spotify": "person:anna"},
    "kodi": {"tmdb": "person:anna"},
    "radio": {"spotify": "household", "tmdb": "typed"},
    "old": {"tmdb": "household"},
}


def fleet():
    docs = [{"id": k, "state": "removed" if k == "old" else "running", "subscriptions": v}
            for k, v in APPS.items()]  # fmt: skip
    return SimpleNamespace(store=SimpleNamespace(list=lambda kind: docs))


def test_a_change_reaches_the_applications_bound_to_it():
    rt_ = fleet()
    # The household's entry also stands behind each person's: the lookup goes on to it.
    assert changes.reached(rt_, "household", "tmdb") == ["jelly", "kodi"]
    assert changes.reached(rt_, "person:anna", "tmdb") == ["kodi"]
    assert changes.reached(rt_, "person:ben", "tmdb") == []
    assert changes.reached(rt_, "household", "spotify") == ["jelly", "radio"]
    assert changes.reached(rt_, "household", "trakt") == []
    with pytest.raises(ValueError):
        changes.reached(rt_, "anybody", "tmdb")


def following(monkeypatch, answers):
    """`configure.follow_source` answering from `answers` per application, recorded."""
    calls = []

    async def follow(rt_, workload_id, by, reason):
        calls.append((workload_id, by, reason))
        made = answers[workload_id]
        if isinstance(made, Exception):
            raise made
        return made

    monkeypatch.setattr(configure, "follow_source", follow)
    return calls


async def test_one_job_per_application_whose_values_differ(monkeypatch):
    calls = following(monkeypatch, {"jelly": "job-1", "kodi": None})
    assert await changes.source_changed(fleet(), "household", "tmdb", "carl", "why") == ["job-1"]
    assert calls == [("jelly", "carl", "why"), ("kodi", "carl", "why")]


async def test_one_application_that_fails_keeps_no_other_from_following(monkeypatch, caplog):
    following(monkeypatch, {"jelly": RuntimeError("made-up-secret-value"), "kodi": "job-2"})
    assert await changes.source_changed(fleet(), "household", "tmdb", "carl", "why") == ["job-2"]
    assert "RuntimeError" in caplog.text and "made-up-secret-value" not in caplog.text


async def test_a_read_follows_every_entry_that_changed(monkeypatch):
    calls = following(monkeypatch, {"jelly": "job-1", "kodi": None, "radio": "job-3"})
    status = VaultStatus(connected=True, state="ok")

    async def sync(rt_):
        return SyncResult(status, {("household", "spotify"), ("person:anna", "tmdb")})

    monkeypatch.setattr(vault, "sync", sync)
    found, jobs = await changes.synced(fleet(), "system")
    assert found.status is status and jobs == ["job-1", "job-3"]
    assert [(w, by) for w, by, _ in calls] == [
        ("jelly", "system"),
        ("radio", "system"),
        ("kodi", "system"),
    ]
    assert "password manager" in calls[0][2]


async def test_an_application_several_changed_entries_reach_follows_once(monkeypatch):
    # Its second job would replace the first at once, and the first would be named too.
    calls = following(monkeypatch, {"jelly": "job-1", "kodi": "job-2", "radio": None})
    changed = {("household", "tmdb"), ("person:anna", "tmdb"), ("person:anna", "spotify")}
    jobs = await changes.followed(fleet(), changed, "ada", lambda service: f"{service}.")
    assert jobs == ["job-1", "job-2"]
    assert calls == [("jelly", "ada", "tmdb. spotify."), ("kodi", "ada", "tmdb.")]


async def test_the_regular_run_reads_only_when_connected(ready, monkeypatch):
    rt_, run, _bao = ready
    read = []

    async def synced(rt__, by):
        read.append(by)

    monkeypatch.setattr(changes, "synced", synced)
    await changes.tick(rt_)
    assert read == [] and run.calls == []
    await approved(rt_, await vault_job.request(rt_, "ada", body()))
    await changes.tick(rt_)
    assert read == ["system"]


async def test_the_regular_run_reads_the_password_manager(ready):
    rt_, run, _bao = ready
    await approved(rt_, await vault_job.request(rt_, "ada", body()))
    before = len(run.calls)
    await changes.tick(rt_)
    assert len(run.calls) > before


async def test_connecting_follows_what_was_read_and_the_first_sync_reports_nothing(
    ready, monkeypatch
):
    """#580: the entries read at connecting are not changed by the next read."""
    rt_, _run, _bao = ready
    calls = following(monkeypatch, {"jelly": "job-1"})
    monkeypatch.setattr(
        changes, "reached", lambda rt__, holder, service: ["jelly"] if service == "netflix" else []
    )
    done = await approved(rt_, await vault_job.request(rt_, "ada", body()))
    assert done.steps[0].output["jobs"] == ["job-1"]
    assert [(w, by) for w, by, _ in calls] == [("jelly", "ada")] and "netflix" in calls[0][2]
    found, jobs = await changes.synced(rt_, "ada")
    assert (found.status.state, found.changed, jobs) == ("ok", set(), []) and len(calls) == 1
