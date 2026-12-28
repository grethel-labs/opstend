"""After a change to people or groups through OpsTend, the sign-in reads the Directory at
once (#416), by the identity application's own action, and not more often than it helps."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.identity import sync
from opstend.runtime import Runtime
from opstend.workloads import panel_run


class Fleet:
    """A running fleet with a sign-in application `signin` that records its syncs."""

    def __init__(self, rt: Runtime, client: TestClient, monkeypatch) -> None:
        self.rt, self.client = rt, client
        self.apps = {"signin": True}
        self.ran: list[tuple[str, str, object, bool]] = []
        self.error: panel_run.PanelError | None = None
        self.action: object = sync.ACTION
        monkeypatch.setattr(rt, "demo", False)
        monkeypatch.setattr(sync, "identity_apps", lambda _rt: dict(self.apps))
        monkeypatch.setattr(panel_run, "action_of", self._action_of)
        monkeypatch.setattr(panel_run, "run", self._run)

    def _action_of(self, _rt, _workload, action_id):
        if self.action is None:
            raise panel_run.NotFound("This application has no such command.")
        assert action_id == "source-sync"
        return self.action

    async def _run(self, _rt, workload, action, given, preview=False):
        self.ran.append((workload, action, given, preview))
        if self.error:
            raise self.error

    def change(self, job: str) -> None:
        self.client.portal.call(sync.request, self.rt, job)

    def keep(self, after: float = 0) -> None:
        now = datetime.now(UTC) + timedelta(seconds=after)
        self.client.portal.call(sync.keep, self.rt, now)

    def audit(self) -> list[tuple[str, str, str]]:
        return [
            (e["target"], e["job_id"], e["outcome"])
            for e in self.rt.audit.entries(limit=200)
            if e["action"] == "identity.source_sync"
        ]


@pytest.fixture
def fleet(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.get("/api/session")
        yield Fleet(rt, client, monkeypatch)
        rt.demo = True


def test_a_change_is_read_at_once_and_only_once(fleet):
    fleet.keep()
    assert fleet.ran == [], "nothing changed"
    fleet.change("job-1")
    fleet.keep()
    # The fixed action of the identity application, without any input.
    assert fleet.ran == [("signin", "source-sync", None, False)]
    assert fleet.audit() == [("workload/signin", "job-1", "ok")]
    fleet.keep(after=3600)
    assert len(fleet.ran) == 1


def test_many_changes_make_one_following_sync(fleet):
    fleet.change("job-1")
    fleet.keep()
    for n in range(2, 30):
        fleet.change(f"job-{n}")
        fleet.keep(after=10)
    assert len(fleet.ran) == 1, "not again so soon"
    fleet.keep(after=sync.SPACING.total_seconds() + 1)
    fleet.keep(after=3600)
    assert len(fleet.ran) == 2
    assert {job for _, job, _ in fleet.audit()} == {"job-1", "job-29"}


def test_it_waits_while_the_sign_in_is_worked_on_and_is_not_lost(fleet, monkeypatch):
    busy = {"workload/signin"}
    monkeypatch.setattr(fleet.rt, "_busy", lambda: busy)
    fleet.change("job-1")
    fleet.keep()
    fleet.keep(after=3600)
    assert fleet.ran == []
    busy.clear()
    fleet.keep(after=3601)
    assert len(fleet.ran) == 1


def test_a_new_leader_runs_what_the_old_one_did_not_finish_and_not_at_the_same_time(fleet):
    fleet.change("job-1")
    # The old leader noted its start and was gone.
    started = {"started": datetime.now(UTC).isoformat()}
    fleet.client.portal.call(
        fleet.rt.write, {"op": "put", "kind": sync.STATE[0], "id": sync.STATE[1], "data": started}
    )
    fleet.keep(after=30)
    assert fleet.ran == [], "it may still be running"
    fleet.keep(after=sync.SPACING.total_seconds() + 1)
    assert len(fleet.ran) == 1
    assert sync.SPACING.total_seconds() > panel_run.TIMEOUT


def test_a_failure_is_noted_and_left_to_the_next_regular_sync(fleet):
    fleet.error = panel_run.PanelError("The sync of the Directory failed.")
    fleet.change("job-1")
    fleet.keep()
    fleet.keep(after=3600)
    assert len(fleet.ran) == 1
    assert fleet.audit() == [("workload/signin", "job-1", "failed")]


@pytest.mark.parametrize("why", ["no identity application", "stopped", "no such action"])
def test_without_something_to_ask_all_stays_as_it_was(fleet, why):
    if why == "no identity application":
        fleet.apps = {}
    elif why == "stopped":
        fleet.apps = {"signin": False}
    else:
        fleet.action = None
    fleet.change("job-1")
    fleet.keep()
    assert fleet.ran == [] and fleet.audit() == []


def test_only_a_change_by_an_application_that_manages_the_directory_asks(fleet):
    def wanted() -> str:
        return str(fleet.rt.store.meta(sync.WANTED) or "")

    uses = [{"slot": "directory"}]
    for wid, doc in (("panel", {"uses": uses}), ("signin", {"uses": uses}), ("other", {})):
        fleet.rt.store.put("workload", wid, {"id": wid, **doc})
    for wid in ("other", "signin"):
        fleet.client.portal.call(panel_run._people_may_have_changed, fleet.rt, wid, "job-7")
        assert wanted() == "", wid
    fleet.client.portal.call(panel_run._people_may_have_changed, fleet.rt, "panel", "job-8")
    assert wanted().endswith(" job-8")
