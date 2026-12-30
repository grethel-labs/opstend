"""`diagnose_job`: the system finds the facts and the likely cause of a failed job, without
a model, and never quotes a line of a log."""

import asyncio
import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from opstend import diagnosis as diagnose
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.core.models import utcnow
from opstend.i18n import tr
from opstend.runtime import Runtime
from opstend.workloads import manager, plan
from opstend.workloads.backends import podman
from opstend.zorec import assistant
from opstend.zorec.providers import ProviderError, Reply
from test_ai_tools import Mcp, access
from test_zorec_tools import Model

SENTINEL = "zq-raw-log-line-7731"


def failed_job(error="1 check failed", trial=None, job_id="j1", target="workload/w1", ago=0):
    at = utcnow() - timedelta(hours=ago)
    step = Step(
        action="workload.update",
        title="Update",
        state=StepState.FAILED,
        error=error,
        output={"trial": trial} if trial else {},
        started_at=at,
        finished_at=at,
    )
    return Job(
        id=job_id,
        title="Update App",
        category="update",
        target=target,
        state=JobState.FAILED,
        steps=[step],
        created_at=at,
        updated_at=at,
    )


def container(service="app", log="", **more):
    return {
        "service": service,
        "status": "exited",
        "exit": 1,
        "restarts": 3,
        "oom": False,
        "memory_mb": 256,
        "log": log,
        **more,
    }


def trial(*containers, cause=None):
    return {"containers": list(containers), **({"cause": cause} if cause else {})}


def run(job, **more):
    return diagnose.job(job, **more)


def top(found):
    assert found["causes"], found
    return found["causes"][0]


def checked(found):
    """Every cause rests on facts that exist, and no line of a log is quoted."""
    ids = {f["id"] for f in found["facts"]}
    for cause in found["causes"]:
        assert cause["evidence"] and set(cause["evidence"]) <= ids, cause
        assert cause["next_step"]
    assert SENTINEL not in json.dumps(found, default=str)
    return found


def test_an_exit_code_nobody_knows_is_not_said_to_be_zero():
    ended = container(oom=True)
    del ended["exit"]  # a Proxmox container
    found = checked(run(failed_job(trial=trial(ended))))
    said = [str(f["text"]) for f in found["facts"]]
    assert any("exit code not known" in x for x in said) and not any("code 0" in x for x in said)


def test_out_of_memory_is_sure_and_names_the_limit():
    found = checked(run(failed_job(trial=trial(container(oom=True, log=SENTINEL)))))
    cause = top(found)
    assert (cause["kind"], cause["certainty"]) == ("out_of_memory", "sure")
    assert "256" in cause["text"]


@pytest.mark.parametrize(
    "line, kind, certainty",
    [
        ("write failed: no space left on device", "disk_full", "likely"),
        ("listen tcp 0.0.0.0:8080: bind: address already in use", "port_in_use", "likely"),
        ("Temporary failure in name resolution", "name_resolution", "likely"),
        ("connect: no route to host", "unreachable", "likely"),
        ("x509: certificate has expired or is not yet valid", "certificate", "likely"),
        ("Error making API request: Vault is sealed", "secrets_sealed", "likely"),
        ('Traceback (most recent call last):\n  File "x"\nKeyError: port', "crash", "likely"),
    ],
)
def test_a_line_of_a_log_names_the_cause_without_being_quoted(line, kind, certainty):
    seen = trial(container(log=f"{line} {SENTINEL}"))
    found = checked(run(failed_job(trial=seen)))
    cause = top(found)
    assert (cause["kind"], cause["certainty"]) == (kind, certainty)


def machine_with_disk(used):
    return {
        "id": "linux:a",
        "shown_name": "a",
        "health": "ok",
        "capacity": {"disk_gb": 100},
        "usage": {"disk_gb": used},
    }


def no_space(line="write failed: no space left on device", **more):
    return checked(run(failed_job(trial=trial(container(log=f"{line} {SENTINEL}"))), **more))


def test_a_full_disk_is_sure_only_when_the_machine_shows_it_too():
    found = no_space(host=machine_with_disk(97))
    cause = top(found)
    assert (cause["kind"], cause["certainty"]) == ("disk_full", "sure")
    (disk,) = [f for f in found["facts"] if "97" in f["text"]]
    assert disk["id"] in cause["evidence"]


def test_no_space_on_a_machine_with_room_points_at_a_smaller_store():
    cause = top(no_space(host=machine_with_disk(30)))
    assert (cause["kind"], cause["certainty"]) == ("disk_full", "likely")
    assert "smaller store" in cause["text"] and "disk is full" not in cause["text"].lower()
    assert "/tmp" in cause["next_step"]


@pytest.mark.parametrize(
    "line",
    [
        "Error: ENOSPC: System limit for number of file watchers reached, watch '/app'",
        "inotify_add_watch(3, /data) failed: No space left on device",
    ],
)
def test_the_limit_of_watched_files_is_not_a_full_disk(line):
    cause = top(no_space(line, host=machine_with_disk(97)))
    assert (cause["kind"], cause["certainty"]) == ("file_watchers", "likely")
    assert "max_user_watches" in cause["next_step"]


def test_a_host_the_way_out_refused_is_named():
    egress = container(
        "egress", status="running", log=f"TCP_DENIED/403 CONNECT bad.example:443\n{SENTINEL}"
    )
    kept = {"kind": "host_refused", "service": "app", "hosts": ["bad.example"]}
    found = checked(run(failed_job(trial=trial(egress, cause=kept))))
    cause = top(found)
    assert (cause["kind"], cause["certainty"]) == ("host_refused", "sure")
    assert "bad.example" in cause["text"]
    assert cause["tool"] == "prepare_application_egress"


def test_a_check_that_never_passes_is_open():
    found = checked(run(failed_job(trial=trial(), error="1 check failed")))
    assert (top(found)["kind"], top(found)["certainty"]) == ("check_failed", "open")


def test_an_error_of_a_step_is_recognised():
    found = checked(run(failed_job(error="x509: certificate has expired or is not yet valid")))
    assert (top(found)["kind"], top(found)["certainty"]) == ("certificate", "likely")


def test_what_nothing_explains_stays_without_a_cause():
    found = checked(run(failed_job(error="The thing did not do the thing")))
    assert found["causes"] == []
    assert any("The thing did not do the thing" in f["text"] for f in found["facts"])
    assert "no cause" in found["summary"].lower()


def test_a_job_that_did_not_fail_has_no_cause():
    job = failed_job()
    job.state = JobState.SUCCEEDED
    found = run(job)
    assert found["causes"] == []


def test_secrets_and_long_errors_do_not_leave():
    error = "password=hunter2hunter2 " + "y" * 2000
    text = json.dumps(run(failed_job(error=error)))
    assert "hunter2hunter2" not in text
    assert "y" * 400 not in text


def test_earlier_failures_and_earlier_changes_are_facts():
    job = failed_job(job_id="now")
    earlier = failed_job(job_id="old", ago=30)
    changed = failed_job(job_id="changed", ago=5)
    changed.state = JobState.SUCCEEDED
    changed.title = "Change the settings of App"
    elsewhere = failed_job(job_id="other", target="workload/w2", ago=5)
    found = run(job, others=[job, earlier, changed, elsewhere])
    texts = " | ".join(f["text"] for f in found["facts"])
    assert "Change the settings of App" in texts
    assert "1 time" in texts
    assert any(f.get("href") == "#/jobs/old" for f in found["facts"])
    assert not any(f.get("href") == "#/jobs/other" for f in found["facts"])


def test_the_host_of_the_application_today_is_said_as_today():
    host = {
        "id": "linux:a",
        "shown_name": "a",
        "health": "ok",
        "capacity": {"disk_gb": 100, "memory_mb": 8000},
        "usage": {"disk_gb": 97, "memory_mb": 1000},
    }
    found = run(failed_job(), host=host)
    (disk,) = [f for f in found["facts"] if "97" in f["text"]]
    assert disk["current"] is True


def test_memory_the_host_ended_around_the_job_is_a_fact():
    job = failed_job()
    at = int(job.steps[0].finished_at.timestamp())
    events = [{"at": at - 30, "name": "app-db"}, {"at": at - 90_000, "name": "long-ago"}]
    texts = " ".join(f["text"] for f in run(job, memory=events)["facts"])
    assert "app-db" in texts and "long-ago" not in texts


@pytest.fixture
def client():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as c:
        s = c.get("/api/session", headers={"accept-language": "en"}).json()
        c.headers["x-csrf-token"] = s["csrf"]
        c.rt = rt  # type: ignore[attr-defined]
        yield c


def stored(client, job):
    client.rt.store.put("job", job.id, job.model_dump(mode="json"))
    return job.id


def with_trial_log(client):
    seen = trial(container(log=f"no space left on device {SENTINEL}"))
    return stored(client, failed_job(job_id="diag1", trial=seen))


def test_the_route_answers_and_keeps_the_log_to_itself(client):
    job_id = with_trial_log(client)
    for role in ("admin", "operator", "viewer"):
        token = access(client, f"t-{role}", role=role, kind="api")
        answer = client.get(
            f"/api/diagnose/jobs/{job_id}", headers={"authorization": f"Bearer {token}"}
        )
        assert answer.status_code == 200, answer.text
        assert answer.json()["causes"][0]["kind"] == "disk_full"
        assert SENTINEL not in answer.text
    assert client.get("/api/diagnose/jobs/nope").status_code == 404


def test_an_ai_program_gets_the_cause_and_no_line(client):
    job_id = with_trial_log(client)
    mcp = Mcp(client, access(client))
    assert "diagnose_job" in mcp.tools()
    failed, text, _ = mcp.call("diagnose_job", id=job_id)
    assert not failed and "disk_full" in text and SENTINEL not in text


def test_it_reads_in_the_persons_language(client):
    job_id = with_trial_log(client)
    token = access(client, "de", role="viewer", kind="api")
    client.cookies.clear()
    answer = client.get(
        f"/api/diagnose/jobs/{job_id}",
        headers={"authorization": f"Bearer {token}", "accept-language": "de"},
    )
    assert "Platte" in answer.json()["causes"][0]["text"]


def test_a_long_step_title_does_not_become_the_sentence():
    """Live: a step's title is its whole preview text, hundreds of characters."""
    job = failed_job(error="OpenBao is sealed")
    job.steps[0].title = "Install the service as a system service, " + "and so on, " * 30
    found = run(job)
    assert (
        top(found)["text"] == "The secret store is sealed, so Update App could not read its secrets"
    )
    assert all(len(f["text"]) < 300 for f in found["facts"])


@pytest.mark.parametrize("target", ["system/vulnerability-data", "workload/gone"])
def test_the_machine_of_a_job_comes_from_its_steps_when_its_target_has_none(client, target):
    job = failed_job(job_id="diag2", target=target)
    job.steps[0].params = {"host": "linux:nuc-c"}
    stored(client, job)
    answer = client.get("/api/diagnose/jobs/diag2").json()
    assert not any("No machine" in said for said in answer["not_checked"])


# -- an application, a host, a service ----------------------------------------------------


def app_facts(**more):
    return {"id": "w1", "name": "App", "state": "running", "recovery_failed": {}, **more}


def of_app(**more):
    more.setdefault("app", app_facts())
    return checked(diagnose.application(**more))


def test_an_application_without_a_fault_says_so_and_names_no_cause():
    found = of_app(units={"w1-app": {"running": True, "status": "running", "restarts": 0}})
    assert found["causes"] == []
    assert "nothing" in found["summary"].lower()


def test_a_stopped_unit_is_named_and_its_log_read_without_being_quoted():
    found = of_app(
        units={"w1-app": {"running": False, "status": "exited", "restarts": 4}},
        logs={"w1-app": f"bind: address already in use {SENTINEL}"},
    )
    assert (top(found)["kind"], top(found)["certainty"]) == ("port_in_use", "likely")


def test_a_stopped_unit_nothing_explains_is_still_a_cause():
    found = of_app(units={"w1-app": {"running": False, "status": "exited", "restarts": 0}})
    assert (top(found)["kind"], top(found)["certainty"]) == ("stopped", "likely")


def test_a_full_disk_and_a_dependency_that_is_not_there():
    host = {
        "id": "linux:a",
        "shown_name": "a",
        "health": "ok",
        "capacity": {"disk_gb": 100},
        "usage": {"disk_gb": 99},
    }
    needed = [{"title": "Directory", "required": True, "connected": False, "text": "Not there."}]
    found = of_app(host=host, dependencies=needed, app=app_facts(state="failed"))
    assert {c["kind"] for c in found["causes"]} == {"disk_full", "dependency"}


def test_without_a_live_look_it_says_what_was_not_looked_at():
    found = of_app()
    assert any("operator" in said for said in found["not_checked"])


def test_a_host_that_does_not_report_is_a_cause():
    host = {"id": "linux:a", "shown_name": "a", "health": "unknown", "capacity": {}, "usage": {}}
    found = checked(diagnose.machine(host))
    assert top(found)["kind"] == "host_silent"


def units_say(client, monkeypatch, log):
    from opstend.workloads.backends import UnitState

    async def states(self, runner, names, **kw):
        return {n: UnitState(False, "exited", 3) for n in names}

    async def log_tail(self, runner, name, lines=60):
        return log

    monkeypatch.setattr(podman.PodmanBackend, "states", states)
    monkeypatch.setattr(podman.PodmanBackend, "log_tail", log_tail)


def test_who_gets_what_of_an_application(client, monkeypatch):
    units_say(client, monkeypatch, f"no space left on device {SENTINEL}")
    path = "/api/diagnose/objects/kuma"
    viewed = client.get(path).json()
    assert "log_lines" not in viewed  # a page view reads no secret
    # who has the button needs no sentence about who may see the lines
    assert viewed["lines_available"] is True
    assert not any("not repeated" in said for said in viewed["not_checked"])
    admin = client.get(path, params={"lines": 1}).json()
    assert SENTINEL in admin["log_lines"]["kuma-app"]
    # "lines are not repeated" must not stand under the lines
    assert not any("not repeated" in said for said in admin["not_checked"])
    assert admin["causes"][0]["kind"] == "disk_full"
    for role in ("admin", "operator", "viewer"):
        token = access(client, f"o-{role}", role=role, kind="api")
        headers = {"authorization": f"Bearer {token}"}
        answer = client.get(path, params={"lines": 1}, headers=headers)
        assert answer.status_code == 200, answer.text
        assert SENTINEL not in answer.text and "log_lines" not in answer.json()
        assert "lines_available" not in answer.json()
        kinds = [c["kind"] for c in answer.json()["causes"]]
        assert ("disk_full" in kinds) == (role != "viewer"), role
    mcp = Mcp(client, access(client, "bot"))
    failed, text, _ = mcp.call("diagnose_object", id="kuma")
    assert not failed and "disk_full" in text and SENTINEL not in text


def test_a_host_and_a_service_are_objects_too(client):
    assert client.get("/api/diagnose/objects/linux:nuc-c").json()["target"]["kind"] == "host"
    assert client.get("/api/diagnose/objects/media").json()["target"]["kind"] == "service"
    assert client.get("/api/diagnose/objects/nope").status_code == 404


@pytest.mark.parametrize(
    "error, kind, certainty, said",
    [
        (
            "Error: initializing source docker://x: toomanyrequests: You have reached your limit",
            "registry_limit",
            "sure",
            "registry",
        ),
        (
            "Error: initializing source docker://x/y:1: reading manifest 1: manifest unknown",
            "image_unavailable",
            "likely",
            "image",
        ),
    ],
)
def test_what_a_step_really_says_names_the_cause(error, kind, certainty, said):
    cause = top(checked(run(failed_job(error=error))))
    assert (cause["kind"], cause["certainty"]) == (kind, certainty)
    assert said in cause["text"]


class NothingListens:
    async def run(self, *args, **kwargs):
        raise OSError("not here")


def said_by_the_deployment():
    """OpsTend's own message about a taken port, from the code that writes it."""
    return asyncio.run(manager.port_failure("Start app", ("10.0.0.1", 80), NothingListens()))


def said_by_the_check_before(monkeypatch):
    monkeypatch.setattr(plan, "port_clashes", lambda *a, **k: [plan.Clash(3001, "python3", True)])
    return tr("a cannot take {name}: {why}", name="App", why=plan.port_conflicts(None, None, [])[0])


def test_a_taken_port_is_known_by_the_message_itself_not_its_words(monkeypatch):
    for said, port in (
        (said_by_the_deployment(), "80"),
        (said_by_the_check_before(monkeypatch), "3001"),
    ):
        job = failed_job(error=said)
        assert job.steps[0].i18n.get("error"), "the step keeps the message's own key"
        cause = top(checked(run(job)))
        assert (cause["kind"], cause["certainty"]) == ("port_in_use", "sure")
        assert port in cause["text"]


def test_an_application_that_asks_too_often_is_no_registry_limit():
    seen = trial(container(log="API said: toomanyrequests"))
    kinds = [c["kind"] for c in run(failed_job(trial=seen))["causes"]]
    assert "registry_limit" not in kinds


def test_the_sentence_names_the_application_not_the_job():
    job = failed_job(error="connect: no route to host")
    job.title = "Install App"
    assert top(run(job, subject="App"))["text"].startswith("App could not reach")


def test_values_of_a_machine_with_room_are_not_told():
    host = {
        "id": "linux:a",
        "shown_name": "a",
        "capacity": {"disk_gb": 100, "memory_mb": 8000},
        "usage": {"disk_gb": 30, "memory_mb": 1000},
    }
    texts = " ".join(f["text"] for f in run(failed_job(), host=host)["facts"])
    assert "Disk of" not in texts and "Memory of" not in texts
    # asked about the machine itself, its values are the answer
    said = " ".join(f["text"] for f in diagnose.machine(host)["facts"])
    assert "30 of 100" in said and "1000 of 8000" in said


def ended(job, name, of=None, limit=False):
    at = int(job.steps[0].finished_at.timestamp())
    return {"at": at - 30, "name": name, "of": of, "limit": limit}


def test_memory_that_ended_something_of_the_application_is_the_likely_cause():
    job = failed_job()
    of = {"kind": "container", "name": "w1-db", "app": "w1"}
    found = checked(run(job, memory=[ended(job, "postgres", of)]))
    cause = top(found)
    assert (cause["kind"], cause["certainty"]) == ("out_of_memory", "likely")


def test_memory_that_ended_something_else_leaves_it_open():
    job = failed_job()
    other = {"kind": "container", "name": "other-db", "app": "other"}
    cause = top(checked(run(job, memory=[ended(job, "postgres", other)])))
    assert (cause["kind"], cause["certainty"]) == ("out_of_memory", "open")
    # another one that only reached its own limit says nothing about the machine
    assert run(job, memory=[ended(job, "postgres", other, limit=True)])["causes"] == []


def test_the_sentences_carry_no_clock_time_the_page_shows_it():
    job = failed_job(job_id="now")
    earlier = failed_job(job_id="old", ago=30)
    changed = failed_job(job_id="changed", ago=5)
    changed.state = JobState.SUCCEEDED
    found = run(job, others=[job, earlier, changed], memory=[ended(job, "app-db")])
    timed = [f for f in found["facts"] if "at" in f]
    assert len(timed) >= 4
    assert not any("UTC" in f["text"] for f in found["facts"])


def test_an_application_hit_by_memory_lately_says_so_an_old_end_does_not():
    now = int(utcnow().timestamp())
    of = {"kind": "container", "name": "w1-app", "app": "w1"}
    app = app_facts(state="failed", services=[{"name": "app"}])
    recent = of_app(app=app, memory=[{"at": now - 3600, "name": "java", "of": of}])
    assert (top(recent)["kind"], top(recent)["certainty"]) == ("out_of_memory", "likely")
    old = of_app(app=app, memory=[{"at": now - 20 * 86400, "name": "java", "of": of}])
    assert "out_of_memory" not in [c["kind"] for c in old["causes"]]


def test_a_disk_full_for_everyone_but_root_counts_as_full():
    # ext4 keeps 5 % back for root: a completely full disk reads as little as 92 % used.
    cause = top(no_space(host=machine_with_disk(92)))
    assert (cause["kind"], cause["certainty"]) == ("disk_full", "sure")


def test_the_stored_answer_comes_without_asking_the_machine(client, monkeypatch):
    asked = []

    async def states(self, runner, names, **kw):
        asked.append(names)
        return {}

    monkeypatch.setattr(podman.PodmanBackend, "states", states)
    found = client.get("/api/diagnose/objects/kuma", params={"live": 0}).json()
    assert not asked
    assert any("were not asked" in said for said in found["not_checked"])


def test_lines_say_when_a_secret_could_not_be_hidden(client, monkeypatch):
    units_say(client, monkeypatch, "a line")

    def broken(secret):
        raise RuntimeError("sealed")

    doc = client.rt.store.get("workload", "kuma")
    client.rt.store.put("workload", "kuma", {**doc, "secrets": {"KEY": "nowhere"}})
    monkeypatch.setattr(client.rt.vault, "reveal", broken)
    found = client.get("/api/diagnose/objects/kuma", params={"lines": 1}).json()
    assert "could not be read" in found["log_lines_note"]
    assert "may be in these lines" in found["log_lines_note"]


def restarted(started):
    return {"w1-app": {"running": True, "status": "running", "restarts": 5, "started": started}}


def test_restarts_long_ago_are_a_fact_not_a_cause():
    old = (utcnow() - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S.123456 +0000 UTC")
    found = of_app(units=restarted(old), logs={"w1-app": "no space left on device"})
    assert found["causes"] == []
    assert any("restarts: 5" in f["text"] for f in found["facts"])


def test_restarts_just_now_are_read_as_the_case_at_hand():
    now = (utcnow() - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S.123456 +0000 UTC")
    found = of_app(units=restarted(now), logs={"w1-app": "bind: address already in use"})
    assert top(found)["kind"] == "port_in_use"


def test_a_next_step_names_only_what_can_really_be_done():
    # A port cannot be given to an installed application, its memory limit cannot be
    # changed, and OpsTend keeps no mirror of a registry.
    steps = [
        top(run(failed_job(error="listen: address already in use")))["next_step"],
        top(run(failed_job(trial=trial(container(oom=True)))))["next_step"],
        top(run(failed_job(error="toomanyrequests")))["next_step"],
        top(run(failed_job(error="Vault is sealed")))["next_step"],
    ]
    assert "choose another host" in steps[0] and "give the application" not in steps[0]
    assert "more memory to" not in steps[1] and "host with more memory" in steps[1]
    assert not steps[1].startswith("Give")
    assert "mirror" not in steps[2]
    assert "Settings, Secrets" in steps[3]
    assert not any("run the job again" in step for step in steps)


def test_a_machine_that_is_silent_is_not_said_to_be_asked_later(client):
    doc = client.rt.store.get("workload", "kuma")
    host = client.rt.store.get("host", doc["host_id"])
    client.rt.store.put("host", doc["host_id"], {**host, "health": "unknown"})
    found = client.get("/api/diagnose/objects/kuma", params={"live": 0}).json()
    assert any("could not be asked" in said for said in found["not_checked"])
    assert not any("from what was stored" in said for said in found["not_checked"])


def asked(client, question, lang="en"):
    answer = client.post(
        "/api/zorec", json={"question": question}, headers={"accept-language": lang}
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


def test_without_a_model_zorec_answers_why_with_the_diagnosis(client, monkeypatch):
    units_say(client, monkeypatch, f"bind: address already in use {SENTINEL}")
    said = asked(client, "Why is Uptime Kuma broken?")
    assert said["source"] == "rules"
    assert "already taken" in said["text"] and "Next step:" in said["text"]
    assert SENTINEL not in json.dumps(said)
    job_id = stored(
        client, failed_job(job_id="j-why-1", error="Vault is sealed", target="workload/kuma")
    )
    said = asked(client, f"why did the job {job_id} fail?")
    assert "sealed" in said["text"] and "Settings, Secrets" in said["text"]


def test_a_question_that_only_says_why_is_not_taken_for_it(client):
    said = asked(client, "why is Uptime Kuma printed?")
    assert "Next step:" not in said["text"]


def killed(at):
    of = {"kind": "container", "name": "w1-app", "app": "w1"}
    return {"at": int(at.timestamp()), "name": "java", "of": of}


def stamp(at):
    return at.strftime("%Y-%m-%d %H:%M:%S.123456 +0000 UTC")


def test_a_kill_after_which_the_unit_ran_again_explains_nothing_now():
    # Seen live: stopped by hand hours after a kill, and memory was still named.
    kill = utcnow() - timedelta(hours=2)
    stopped = {"running": False, "status": "exited", "restarts": 0}
    again = of_app(
        units={"w1-app": {**stopped, "started": stamp(kill + timedelta(hours=1))}},
        memory=[killed(kill)],
    )
    assert [c["kind"] for c in again["causes"]] == ["stopped"]
    since = of_app(
        units={"w1-app": {**stopped, "started": stamp(kill - timedelta(hours=1))}},
        memory=[killed(kill)],
    )
    assert "out_of_memory" in [c["kind"] for c in since["causes"]]


def test_an_old_kill_is_no_cause_for_an_application_that_runs_well():
    found = of_app(memory=[killed(utcnow() - timedelta(hours=2))])
    assert found["causes"] == []


def test_an_object_is_found_by_its_name_too(client):
    # Seen live: a small model asked for "Advisories", the name the person used.
    for name, ident in (("Uptime Kuma", "kuma"), ("uptime kuma", "kuma"), ("nuc-c", "linux:nuc-c")):
        answer = client.get(f"/api/diagnose/objects/{name}")
        assert answer.status_code == 200, name
        assert answer.json()["target"]["id"] == ident


def gone(**how):
    return {"w1-app": {"running": False, "status": "exited", "restarts": 0, **how}}


def test_a_stopped_unit_says_how_it_ended():
    said = [f["text"] for f in of_app(units=gone(exit_code=7))["facts"]]
    assert any("exit code 7" in str(x) for x in said)
    said = [f["text"] for f in of_app(units=gone(exit_code=None))["facts"]]
    assert any("exit code not known" in str(x) for x in said)
    assert not any("exit code 0" in str(x) for x in said)


def test_a_unit_that_reached_its_memory_limit_names_that_as_likely():
    found = of_app(units=gone(exit_code=137, out_of_memory=True))
    assert [(c["kind"], c["certainty"]) for c in found["causes"]] == [("out_of_memory", "likely")]
    assert not any("Exit codes" in str(x) for x in found["not_checked"])


def test_the_live_look_carries_how_a_unit_ended(client, monkeypatch):
    from opstend.workloads.backends import UnitState

    async def states(self, runner, names, **kw):
        return {n: UnitState(False, "exited", 0, exit_code=137, out_of_memory=True) for n in names}

    async def log_tail(self, runner, name, lines=60):
        return ""

    monkeypatch.setattr(podman.PodmanBackend, "states", states)
    monkeypatch.setattr(podman.PodmanBackend, "log_tail", log_tail)
    found = client.get("/api/diagnose/objects/kuma").json()
    assert found["causes"][0]["kind"] == "out_of_memory"
    assert any("exit code 137" in said["text"] for said in found["facts"])


def test_an_application_is_found_by_the_name_its_own_service_shares(client):
    client.rt.store.put(
        "service", "wl-kuma", {"id": "wl-kuma", "name": "Uptime Kuma", "workload_id": "kuma"}
    )
    found = client.get("/api/diagnose/objects/Uptime Kuma").json()
    assert found["target"]["kind"] == "application"


def with_model(client, monkeypatch, *script):
    assistant._no_tools.clear()
    model = Model(*script)
    monkeypatch.setattr(type(client.rt), "provider", property(lambda _self: model))
    return model


def sent(model):
    return model.chats[0]["messages"][-1]["content"]


def running(client, monkeypatch):
    from opstend.workloads.backends import UnitState

    async def states(self, runner, names, **kw):
        return {n: UnitState(True, "running", 0) for n in names}

    monkeypatch.setattr(podman.PodmanBackend, "states", states)


def test_a_clear_cause_answers_at_once_and_offers_the_model(client, monkeypatch):
    units_say(client, monkeypatch, f"bind: address already in use {SENTINEL}")
    model = with_model(client, monkeypatch, Reply("Because of the port.", "m"))
    said = asked(client, "Why is Uptime Kuma broken?")
    assert not model.chats and said["source"] == "rules" and said["deeper"] is True
    assert "Next step:" in said["text"]
    more = client.post(
        "/api/zorec", json={"question": "Why is Uptime Kuma broken?", "deeper": True}
    ).json()
    assert more["source"] == "model" and more["deeper"] is False
    assert "<diagnosis>" in sent(model) and "already taken" in sent(model)
    assert SENTINEL not in sent(model)
    assert more["used"]


@pytest.mark.parametrize(
    "question",
    [
        "Why is Uptime Kuma broken and how do I prevent that?",
        "Why is Uptime Kuma broken? Is it the same as last week?",
        "What's wrong with Uptime Kuma compared to yesterday evening?",
    ],
)
def test_more_in_the_question_goes_to_the_model_with_the_diagnosis(client, monkeypatch, question):
    units_say(client, monkeypatch, "bind: address already in use")
    model = with_model(client, monkeypatch, Reply("Here is why.", "m"))
    assert asked(client, question)["source"] == "model"
    assert "already taken" in sent(model)


def test_without_a_cause_the_model_words_it_with_the_diagnosis(client, monkeypatch):
    running(client, monkeypatch)
    model = with_model(client, monkeypatch, Reply("Nothing shows.", "m"))
    said = asked(client, "Why is Uptime Kuma broken?")
    assert said["source"] == "model" and "<diagnosis>" in sent(model)


@pytest.mark.parametrize(
    "question",
    [
        "Why should I install Uptime Kuma?",
        "Why is Uptime Kuma better than Plex?",
        "Warum sollte ich Uptime Kuma installieren?",
        "Warum ist Uptime Kuma besser als Plex?",
        "Pourquoi installer Uptime Kuma ?",
        "Perché dovrei installare Uptime Kuma?",
        "¿Por qué instalar Uptime Kuma?",
    ],
)
def test_a_why_about_something_else_gets_no_diagnosis(client, monkeypatch, question):
    units_say(client, monkeypatch, "bind: address already in use")
    model = with_model(client, monkeypatch, Reply("Because.", "m"))
    said = asked(client, question)
    assert said["source"] == "model" and "<diagnosis>" not in sent(model)


def test_a_name_two_things_share_is_said(client, monkeypatch):
    units_say(client, monkeypatch, "bind: address already in use")
    client.rt.store.put("service", "other", {"id": "other", "name": "Uptime Kuma"})
    with_model(client, monkeypatch)
    said = asked(client, "Why is Uptime Kuma broken?")
    assert "I mean the application Uptime Kuma" in said["text"]


def test_a_model_that_does_not_answer_leaves_the_diagnosis(client, monkeypatch):
    units_say(client, monkeypatch, "bind: address already in use")
    with_model(client, monkeypatch, ProviderError("gone"))
    said = asked(client, "Why is Uptime Kuma broken and how do I prevent that?")
    assert said["source"] == "rules" and "Next step:" in said["text"]


def apps(client, *names):
    doc = client.rt.store.get("workload", "kuma")
    for n, name in enumerate(names):
        client.rt.store.put("workload", f"a{n}", {**doc, "id": f"a{n}", "name": name})


def meant(client, question):
    why = client.rt.zorec()._why(question.lower())
    return [t.name for t in why.targets] if why else []


@pytest.mark.parametrize(
    "question, names",
    [
        ("Why is Go broken?", ["Go"]),
        ("Why is Home Assistant down?", ["Home Assistant"]),  # not also "Home"
        ("Why is Paper-less broken?", ["Paper-less"]),
        ("Why is the going so slow, is something broken?", []),
        ("Why is the homepage down?", []),
        ("Why is my mood broken-hearted today?", ["Mood"]),
        ("Why is the moodboard broken?", []),
        ("Warum ist Homes Dienst kaputt?", ["Home"]),
        ("Was stimmt nicht mit Moods Anzeige?", ["Mood"]),
        ("Warum ist die Homepage kaputt?", []),
        ("Warum ist Go ausgefallen?", ["Go"]),
        ("Pourquoi Mood est en panne ?", ["Mood"]),
        ("Pourquoi Google est en panne ?", []),
        ("Perché Home non funziona?", ["Home"]),
        ("Perché gomma non funziona?", []),
        ("¿Por qué falla Go?", ["Go"]),
        ("¿Por qué Go no funciona?", ["Go"]),
        ("¿Por qué algo no funciona?", []),
        ("Why can't Mood reach Home?", ["Mood", "Home"]),
        ("Warum erreicht Mood die Go nicht?", ["Go", "Mood"]),
    ],
)
def test_which_questions_name_what(client, question, names):
    apps(client, "Go", "Home", "Home Assistant", "Mood", "Paper-less")
    assert sorted(meant(client, question)) == sorted(names)


def test_two_things_named_are_both_looked_at_for_the_model(client, monkeypatch):
    units_say(client, monkeypatch, "bind: address already in use")
    apps(client, "Mood", "Home")
    model = with_model(client, monkeypatch, Reply("Because.", "m"))
    said = asked(client, "Why can't Mood reach Home?")
    assert said["source"] == "model"
    assert "Mood" in sent(model) and sent(model).count('"summary"') == 2


def test_two_applications_of_one_name_are_both_named(client, monkeypatch):
    units_say(client, monkeypatch, "bind: address already in use")
    apps(client, "Twin", "Twin")
    said = asked(client, "Why is Twin broken?")
    assert len(said["links"]) == 2


def test_a_model_is_told_when_the_diagnosis_found_no_cause(client, monkeypatch):
    running(client, monkeypatch)
    model = with_model(client, monkeypatch, Reply("Nothing shows.", "m"))
    asked(client, "Why is Uptime Kuma broken?")
    assert "found NO cause" in sent(model)


def test_without_a_cause_a_small_model_gets_no_events_to_mistake_for_one():
    looked = [("t", {"summary": "No fault.", "causes": [], "facts": [{"text": "Open incident: x"}],
                     "not_checked": []})]  # fmt: skip
    assert "Open incident" not in assistant._diagnosed(looked)
