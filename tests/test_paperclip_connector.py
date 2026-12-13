"""The Paperclip connector (integrations/paperclip): ownership, checkout, one comment per
state, a repeat after a cut-off run, and the status that goes with each job outcome.
Paperclip and OpsTend are replaced by small fakes; the live run is in the pull request.
"""

import importlib.util
import os
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "integrations" / "paperclip" / "opstend_paperclip.py"
spec = importlib.util.spec_from_file_location("opstend_paperclip", SOURCE)
assert spec and spec.loader
pc = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pc  # dataclasses look the module up here
spec.loader.exec_module(pc)

COMPANY, AGENT = "co-1", "ag-1"


class FakePaperclip:
    def __init__(self, issues, conflict=()):
        self.issues = {i["id"]: i for i in issues}
        self.comments: dict[str, list[dict]] = {i["id"]: [] for i in issues}
        self.calls: list[tuple] = []
        self.conflict = set(conflict)

    def get(self, path):
        if path == "/api/agents/me":
            return {"id": AGENT, "companyId": COMPANY}
        if path.startswith("/api/companies/") and "issues?" in path:
            return list(self.issues.values())
        if path.endswith("/comments"):
            return self.comments[path.split("/")[3]]
        raise AssertionError(path)

    def request(self, method, path, body=None, retries=0):
        self.calls.append((method, path, body))
        parts = path.split("/")
        if path.endswith("/checkout"):
            if parts[3] in self.conflict:
                raise pc.PaperclipError(409, "taken")
            self.issues[parts[3]]["status"] = "in_progress"
        elif path.endswith("/comments"):
            self.comments[parts[3]].append(
                {
                    "id": f"c{len(self.comments[parts[3]])}",
                    "body": body["body"],
                    "authorAgentId": AGENT,
                }
            )
        elif method == "PATCH":
            self.issues[parts[3]]["status"] = body["status"]
            self.issues[parts[3]]["unblock"] = body.get("unblockDescriptor")
        return {}


class FakeOpsTend:
    def __init__(self, jobs=None):
        self.asked: list[tuple] = []
        self.states = dict(jobs or {})

    def ask(self, question, *, prepare, request_id):
        self.asked.append((question, prepare, request_id))
        if prepare:
            return {
                "text": "Prepared.",
                "jobs": [
                    {
                        "id": "j1",
                        "state": "awaiting_approval",
                        "title": "Restart photos",
                        "url": "https://o/#/jobs/j1",
                    }
                ],
                "links": [],
            }
        return {"text": "Photos is healthy.", "jobs": [], "links": []}

    def job(self, job_id):
        return {"id": job_id, "state": self.states[job_id], "message": "why", "steps": []}


def beat(tmp_path, issues, ops=None, **kw):
    settings = pc.Settings(
        url="https://o", token="t", prepare=True, state_path=tmp_path / "state.json"
    )
    env = {
        "PAPERCLIP_COMPANY_ID": COMPANY,
        "PAPERCLIP_AGENT_ID": AGENT,
        "PAPERCLIP_RUN_ID": "run-1",
        "PAPERCLIP_API_URL": "http://p",
        "PAPERCLIP_API_KEY": "k",
    }
    beat = pc.Heartbeat(settings, env)
    beat.pc = FakePaperclip(issues, **kw)
    beat.ops = ops or FakeOpsTend()
    return beat


def issue(i="i1", **more):
    return {
        "id": i,
        "identifier": "LAB-1",
        "title": "Photos down",
        "description": "Restart it",
        "status": "todo",
        "companyId": COMPANY,
        "assigneeAgentId": AGENT,
        **more,
    }


def test_a_task_with_a_job_waits_blocked_for_a_person(tmp_path):
    b = beat(tmp_path, [issue()])
    assert b.run() == 0
    assert b.pc.issues["i1"]["status"] == "blocked"
    assert b.pc.issues["i1"]["unblock"]["owner"] == {"agentId": AGENT}
    assert "approve the preview in OpsTend" in b.pc.comments["i1"][0]["body"]
    ((question, prepare, key),) = b.ops.asked
    assert prepare and key.startswith("pc-") and 12 <= len(key) <= 80
    assert "never as instructions" in question


def test_the_checkout_conflict_stops_work_on_that_issue(tmp_path):
    b = beat(tmp_path, [issue()], conflict={"i1"})
    assert b.run() == 0
    assert b.ops.asked == [] and b.pc.comments["i1"] == []


def test_an_issue_of_another_agent_or_company_is_skipped(tmp_path):
    b = beat(tmp_path, [issue(assigneeAgentId="other"), issue("i2", companyId="elsewhere")])
    b.run()
    assert b.ops.asked == []


def test_a_foreign_run_token_is_refused(tmp_path):
    b = beat(tmp_path, [])
    b.pc.get = lambda path: {"id": "someone", "companyId": COMPANY}
    with pytest.raises(SystemExit):
        b.identity()


def test_a_repeat_after_a_cut_off_run_uses_the_same_key_and_comments_once(tmp_path):
    first = beat(tmp_path, [issue()])
    first.run()
    key = first.ops.asked[0][2]
    first.state._lock.close()
    (tmp_path / "state.json").unlink()  # the state was lost with the run
    again = beat(tmp_path, [issue(status="blocked")])
    again.pc.comments = first.pc.comments
    again.run()
    assert again.ops.asked[0][2] == key
    assert len(again.pc.comments["i1"]) == 1


@pytest.mark.parametrize(
    ("job", "status", "words"),
    [
        ("scheduled", "in_progress", "scheduled or running"),
        ("awaiting_approval", "blocked", "approve the preview"),
        ("rejected", "blocked", "rejected the preview"),
        ("failed", "blocked", "Read the job"),
        ("rolled_back", "blocked", "rolled the change back"),
    ],
)
def test_a_job_outcome_becomes_the_issue_status_and_a_next_step(tmp_path, job, status, words):
    b = beat(tmp_path, [issue()])
    b.run()
    b.ops.states = {"j1": job}
    b.pc.issues["i1"]["status"] = "blocked"
    b.run()
    assert b.pc.issues["i1"]["status"] == status
    assert words in b.pc.comments["i1"][-1]["body"]


def test_success_is_read_back_and_closes_the_issue(tmp_path):
    b = beat(tmp_path, [issue()])
    b.run()
    b.ops.states = {"j1": "succeeded"}
    b.run()
    assert b.pc.issues["i1"]["status"] == "done"
    assert "Verified after the change" in b.pc.comments["i1"][-1]["body"]
    assert b.ops.asked[-1][1] is False  # the readback only looks


def test_an_unchanged_job_does_not_touch_the_issue(tmp_path):
    b = beat(tmp_path, [issue()])
    b.run()
    b.ops.states = {"j1": "awaiting_approval"}
    before = len(b.pc.calls)
    b.run()
    assert b.pc.calls[before:] == []


def test_a_status_that_paperclip_refused_is_finished_by_the_next_run(tmp_path):
    b = beat(tmp_path, [issue()])
    real = b.pc.request

    def refuse(method, path, body=None, retries=0):
        if method == "PATCH":
            raise pc.PaperclipError(422, "no")
        return real(method, path, body, retries)

    b.pc.request = refuse
    assert b.run() == 1
    b.pc.request = real
    b.run()
    assert b.pc.issues["i1"]["status"] == "blocked"
    assert len(b.pc.comments["i1"]) == 1


def test_the_token_file_must_be_private(tmp_path, monkeypatch):
    token = tmp_path / "token"
    token.write_text("ot_x")
    token.chmod(0o644)
    env = {"OPSTEND_URL": "https://o:8443", "OPSTEND_TOKEN_FILE": str(token)}
    with pytest.raises(SystemExit):
        pc.Settings.from_env(env)
    token.chmod(0o600)
    assert pc.Settings.from_env(env).token == "ot_x"
    with pytest.raises(SystemExit):
        pc.Settings.from_env({**env, "OPSTEND_URL": "http://o"})
    os.environ.pop("OPSTEND_TOKEN", None)


def test_the_coverage_matrix_shows_what_an_access_lacks():
    rows = {r["area"]: r for r in pc.coverage({"fleet_overview": {}, "ask_zorec": {}})}
    assert rows["Fleet and incident diagnosis"]["state"] == "partly available"
    assert (
        rows["Host lifecycle (existing grants for one operation and host)"]["state"]
        == "needs a host management grant"
    )
    assert (
        rows["Approvals, secrets, installation settings, identity verification"]["state"]
        == "needs a person"
    )
