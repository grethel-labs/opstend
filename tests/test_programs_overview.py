"""The applications page as a shop: adapters joined into programs, installed applications
with the state of their update (docs/design-app-shop.md, "Interfaces")."""

from datetime import UTC, datetime, timedelta

import pytest
import yaml
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.runtime import Runtime
from opstend.workloads import manager, programs
from opstend.workloads.catalog import Adapter, Unfilled
from opstend.workloads.models import Environment, WorkloadState
from settings_jobs import settled


@pytest.fixture
def demo():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        client.rt = rt  # type: ignore[attr-defined]
        yield client


BASE = """
name: Engine
version: "1.0.0"
description: Runs local models.
services:
  - name: web
    image: docker.io/traefik/whoami:v1.11
network: {egress: none}
tests:
  - {name: Answers, service: web, port: 80}
"""


def adapter(adapter_id, program=None, origin=None, status="curated", **more):
    data = yaml.safe_load(BASE)
    data.update(id=adapter_id, status=status, origin=origin, **more)
    if program is not None:
        data["program"] = program
    return Adapter.model_validate(data)


GPU = {"id": "inference", "variant": "GPU", "order": 10, "name": "AI gateway"}
CPU = {"id": "inference", "variant": "CPU", "order": 20, "name": "Other name"}
PART = {"id": "inference", "variant": "Engine only", "order": 5, "part": True}
REPO = "https://github.com/grethel-labs/inference"


def groups(*adapters, builtin=()):
    return {g.id: g for g in programs.group(adapters, set(builtin))}


def test_variants_of_the_same_place_are_one_program():
    found = groups(
        adapter("inference-cpu", CPU),
        adapter("inference-gpu", GPU),
        builtin=("inference-cpu", "inference-gpu"),
    )
    assert list(found) == ["inference"]
    one = found["inference"]
    assert [a.id for a in one.variants] == ["inference-gpu", "inference-cpu"]
    assert one.origin == "builtin" and one.repository is None
    assert one.problems == []


def test_an_adapter_without_a_block_is_a_program_of_its_own():
    found = groups(adapter("whoami"), adapter("gitea"))
    assert set(found) == {"whoami", "gitea"}
    assert found["whoami"].origin == "own"


def test_adapters_of_one_repository_are_one_program():
    found = groups(
        adapter("inf-a", GPU, origin=REPO, status="approved"),
        adapter("inf-b", CPU, origin=REPO + "/", status="approved"),
    )
    assert list(found) == ["inference"]
    assert found["inference"].origin == "source"
    assert found["inference"].repository == REPO


def test_an_adapter_of_another_place_does_not_join():
    found = groups(
        adapter("inference-gpu", GPU),
        adapter("sneaky", CPU, origin="https://github.com/someone/else", status="approved"),
        builtin=("inference-gpu",),
    )
    assert set(found) == {"inference", "inference@sneaky"}
    alone = found["inference@sneaky"]
    assert [a.id for a in alone.variants] == ["sneaky"]
    assert alone.problems and "inference" in alone.problems[0]
    assert found["inference"].problems == []


def test_an_own_adapter_does_not_join_a_built_in_program():
    found = groups(
        adapter("inference-gpu", GPU),
        adapter("mine", CPU, origin="written by anna", status="approved"),
        builtin=("inference-gpu",),
    )
    assert set(found) == {"inference", "inference@mine"}


def test_the_program_is_named_by_its_first_variant():
    one = groups(adapter("b", CPU), adapter("a", GPU), builtin=("a", "b"))["inference"]
    shown = programs.program_head(one)
    assert shown["name"] == "AI gateway"
    assert shown["description"] == "Runs local models."


def test_the_recommended_variant_fits_and_is_no_part():
    one = groups(adapter("e", PART), adapter("g", GPU), adapter("c", CPU), builtin=("e", "g", "c"))[
        "inference"
    ]
    assert programs.recommended(one, {"e": ["h1"], "g": [], "c": ["h1"]}) == "c"
    assert programs.recommended(one, {"e": ["h1"], "g": [], "c": []}) is None


# -- the state of an update --------------------------------------------------------------

NOW = datetime(2026, 12, 19, 12, tzinfo=UTC)


def workload(**changes):
    w = adapter("whoami").instantiate("who", "Who", {}, {})
    w.state, w.host_id = WorkloadState.RUNNING, "linux:a"
    for key, value in changes.items():
        setattr(w, key, value)
    return w


def job(state, minutes=1, done=0, steps=3, **params):
    return Job(
        title="Update",
        category="workload",
        target="workload/who",
        state=state,
        created_at=NOW - timedelta(minutes=minutes),
        steps=[
            Step(
                action="workload.update",
                params={"workload": "who", **params},
                state=StepState.DONE if i < done else StepState.PENDING,
            )
            for i in range(steps)
        ],
    )


OFFER = {"version": "1.12", "kind": "minor"}


def test_nothing_newer_is_no_update():
    assert programs.update_of(workload(), None, [], None) is None


def test_an_offer_is_available():
    found = programs.update_of(workload(), OFFER, [], None)
    assert found["state"] == "available"
    assert found["version"] == "1.12" and found["kind"] == "minor"
    assert found["job"] is None and found["review"] is None
    assert found["step"] is None and found["steps"] is None
    assert found["text"]


def test_a_running_update_says_its_step():
    found = programs.update_of(
        workload(), OFFER, [job(JobState.RUNNING, done=1, images={"web": "x:1.12"})], None
    )
    assert found["state"] == "running"
    assert (found["step"], found["steps"]) == (2, 3)
    assert found["job"]


def test_states_of_open_jobs():
    waits = programs.update_of(workload(), OFFER, [job(JobState.AWAITING_APPROVAL)], None)
    assert waits["state"] == "waits"
    later = NOW + timedelta(hours=3)
    planned = job(JobState.SCHEDULED)
    planned.not_before = later
    scheduled = programs.update_of(workload(), OFFER, [planned], None)
    assert scheduled["state"] == "scheduled"
    assert scheduled["scheduled_for"] == later.isoformat()


def test_the_last_update_failed_or_was_taken_back():
    failed = programs.update_of(workload(), OFFER, [job(JobState.FAILED)], None)
    assert failed["state"] == "failed"
    back = programs.update_of(workload(), OFFER, [job(JobState.ROLLED_BACK)], None)
    assert back["state"] == "taken_back"
    # A later update that worked: nothing of the old one is shown.
    newer = [job(JobState.SUCCEEDED, minutes=1), job(JobState.FAILED, minutes=5)]
    assert programs.update_of(workload(), OFFER, newer, None)["state"] == "available"
    # Nothing offered any more: the failure is history.
    assert programs.update_of(workload(), None, [job(JobState.FAILED)], None) is None


def test_the_most_urgent_state_wins():
    jobs = [job(JobState.AWAITING_APPROVAL, minutes=1), job(JobState.RUNNING, minutes=2)]
    assert programs.update_of(workload(), OFFER, jobs, None)["state"] == "running"


def test_a_review_comes_first_and_is_put_in_the_contracts_form():
    review = {
        "review": "r1",
        "state": "reviewing",
        "steps": [{"n": 1, "state": "done"}, {"n": 2, "state": "running"}, {"n": 3}],
    }
    found = programs.update_of(workload(), OFFER, [job(JobState.AWAITING_APPROVAL)], review)
    assert found["state"] == "reviewing" and found["review"] == "r1"
    assert (found["step"], found["steps"]) == (2, 3)
    assert found["version"] == "1.12" and found["kind"] == "minor" and found["text"]


def test_an_instance_in_the_contracts_form():
    w = workload(environment=Environment.SANDBOX, expires_at=NOW)
    w.tests = [{"name": "Answers", "ok": True}]
    found = programs.instance(w, {"whoami": adapter("whoami")}, {"linux:a": "host-a"}, None)
    assert set(found) == {
        "workload", "name", "variant", "version", "host_name", "environment", "state",
        "role", "expires_at", "checks_passed", "policy", "update", "job",
    }  # fmt: skip
    assert found["variant"] == "whoami" and found["host_name"] == "host-a"
    assert found["environment"] == "sandbox" and found["checks_passed"] is True
    assert found["expires_at"] == NOW.isoformat() and found["role"] == "app"
    gone = programs.instance(workload(adapter="vanished"), {}, {}, None)
    assert gone["variant"] is None and gone["host_name"] is None


def test_the_overview_joins_everything(demo):
    data = demo.get("/api/apps/overview").json()
    assert set(data) == {
        "checked_at", "next_check_at", "looking", "interval_hours", "sources", "problems",
        "update_default", "programs",
    }  # fmt: skip
    assert data["update_default"] in ("autonomous", "automatic", "ask", "off")
    by_id = {p["id"]: p for p in data["programs"]}
    for p in data["programs"]:
        assert set(p) == {
            "id", "name", "description", "category", "publisher", "origin", "repository",
            "version", "status", "mark", "system", "variants", "instances", "waiting",
            "problems", "found",
        }  # fmt: skip
    # Removed applications are not there; every installed one is, once.
    shown = [i["workload"] for p in data["programs"] for i in p["instances"]]
    assert len(shown) == len(set(shown))
    stored = {w["id"] for w in demo.rt.store.list("workload") if w["state"] != "removed"}
    assert set(shown) == stored
    assert by_id["openbao"]["system"] is True
    # The demo shows one program in several variants and the states of updates.
    assert any(len(p["variants"]) > 1 for p in data["programs"])
    states = {i["update"]["state"] for p in data["programs"] for i in p["instances"] if i["update"]}
    assert {"available", "failed", "taken_back"} <= states
    assert any(p["mark"] == "new" and p["found"]["key"] for p in data["programs"])


def test_why_the_fit_is_unknown_is_told_without_the_inner_error(demo, monkeypatch, caplog):
    listed = demo.get("/api/apps/overview").json()["programs"]
    fit = f"/api/apps/programs/{listed[0]['id']}/fit"

    def broken(*_args):
        Adapter.model_validate({"id": "/etc/opstend/key"})

    monkeypatch.setattr(manager, "build", broken)
    r = demo.get(fit)
    assert r.status_code == 200 and r.json()["recommended"] is None
    for v in r.json()["variants"]:
        [reason] = v["reasons"]
        assert (
            reason["text"] == "OpsTend could not check where this variant fits. Its log says why."
        )
    assert "/etc/opstend" not in r.text and "/etc/opstend" in caplog.text

    def unfilled(*_args):
        raise Unfilled("setting address is required")

    monkeypatch.setattr(manager, "build", unfilled)
    [reason] = demo.get(fit).json()["variants"][0]["reasons"]
    assert reason["text"] == "setting address is required"


def test_one_program_and_its_fit(demo):
    listed = demo.get("/api/apps/overview").json()["programs"]
    many = next(p for p in listed if len(p["variants"]) > 1)
    one = demo.get(f"/api/apps/programs/{many['id']}").json()
    assert one["id"] == many["id"]
    assert all(v["definition"]["id"] == v["adapter"] for v in one["variants"])
    assert demo.get("/api/apps/programs/nothing-here").status_code == 404
    fit = demo.get(f"/api/apps/programs/{many['id']}/fit").json()
    assert {v["adapter"] for v in fit["variants"]} == {v["adapter"] for v in many["variants"]}
    for v in fit["variants"]:
        assert isinstance(v["fits"], list)
        assert all(set(r) == {"host", "text"} for r in v["reasons"])
    assert fit["recommended"] is None or fit["recommended"] in {
        v["adapter"] for v in many["variants"] if not v["part"]
    }
    assert demo.get("/api/apps/programs/nothing-here/fit").status_code == 404


def test_every_waiting_version_of_a_program_is_listed(demo):
    from opstend.builder import published
    from opstend.workloads import pending

    # speech-cpu: a newer release that waits for an administrator (following, F's
    # `Found.follow`); speech-gpu: a version of one's own beside the approved one (the
    # pending way, no key).
    report = published.kept(demo.rt.store) or published.Report()
    report.found.append(
        published.Found(
            key="grethel-labs:speech-cpu",
            source="grethel-labs",
            kind=published.SourceKind.GITHUB,
            adapter="speech-cpu",
            name="Speech",
            version="1.3.0",
            repository="https://github.com/grethel-labs/speech",
            file="opstend-adapter.yaml",
            file_url="https://github.com/grethel-labs/speech/releases/tag/v1.3.0",
            sha256="7" * 64,
            follow=published.Follow(
                state="waits",
                adapter="speech-cpu",
                current="1.2.0",
                reasons=[published.Note(text="New hosts to reach")],
            ),
        )
    )
    demo.rt.store.set_meta(published.REPORT, report.model_dump_json())
    gpu = demo.rt.store.get("adapter", "speech-gpu")
    demo.rt.store.put(pending.KIND, "speech-gpu", {**gpu, "version": "1.4.0", "status": "draft"})
    listed = demo.get("/api/apps/overview").json()["programs"]
    speech = next(p for p in listed if p["id"] == "speech")
    assert speech["waiting"] == {
        "version": "1.3.0",
        "status": "waits",
        "reasons": [{"text": "New hosts to reach"}],
        "items": [
            {"adapter": "speech-gpu", "version": "1.4.0", "status": "draft", "key": None,
             "reasons": []},
            {"adapter": "speech-cpu", "version": "1.3.0", "status": "waits",
             "key": "grethel-labs:speech-cpu", "reasons": [{"text": "New hosts to reach"}]},
        ],
    }  # fmt: skip


def test_a_followed_release_that_waits_shows_with_the_key_to_approve_it(demo):
    """The real way: a look in the sources finds a newer release of an approved service
    that may reach more (`opstend.builder.follow`); its program lists it under
    `waiting.items` with the key that approves it, and taking it into the sandbox keeps
    the key."""
    from test_follow_versions import approved
    from test_published_services import ADAPTER, World, acme, look

    acme(demo)
    approved(demo, text=ADAPTER.replace("exposure: lan", "exposure: internal"))
    (item,) = look(demo, World())["found"]
    assert item["follow"]["state"] == "waits"
    notes = next(p for p in demo.get("/api/apps/overview").json()["programs"] if p["id"] == "notes")
    assert notes["version"] == "1.0.0" and notes["mark"] is None
    assert notes["waiting"] == {
        "version": "2.0.0",
        "status": "waits",
        "reasons": [{"text": "Port 8080 of web becomes reachable in your network"}],
        "items": [
            {"adapter": "notes", "version": "2.0.0", "status": "waits", "key": item["key"],
             "reasons": [{"text": "Port 8080 of web becomes reachable in your network"}]},
        ],
    }  # fmt: skip
    assert not [p for p in demo.get("/api/apps/overview").json()["programs"] if p["found"]
                and p["found"]["key"] == item["key"]], "no tile of its own"  # fmt: skip
    taken = demo.post("/api/catalog/published/take", json={"key": item["key"]})
    assert taken.json() == {"saved": "notes", "pending": "2.0.0"}
    notes = next(p for p in demo.get("/api/apps/overview").json()["programs"] if p["id"] == "notes")
    (waits,) = notes["waiting"]["items"]
    assert (waits["status"], waits["key"]) == ("draft", item["key"])
    assert (
        demo.post("/api/catalog/published/approve", json={"key": waits["key"]}).status_code == 200
    )
    notes = next(p for p in demo.get("/api/apps/overview").json()["programs"] if p["id"] == "notes")
    assert (notes["version"], notes["waiting"]) == ("2.0.0", None)


def test_a_newer_release_of_a_built_in_adapter_waits_on_its_tile(demo):
    from opstend.builder import published

    shipped = demo.rt.catalog["advisories"]
    report = published.kept(demo.rt.store)
    newer = published.Found(
        key="grethel-labs:advisories",
        source="grethel-labs",
        kind=published.SourceKind.GITHUB,
        adapter="advisories",
        name="Advisories",
        version="99.0.0",
        repository="https://github.com/grethel-labs/advisories",
        file="opstend-adapter.yaml",
        file_url="https://github.com/grethel-labs/advisories/releases/tag/v99.0.0",
        sha256="8" * 64,
        builtin_version=shipped.version,
        newer=True,
    )
    report.found.append(newer)
    report.gaps.append(published.Gap(source="grethel-labs", subject="x/y", text="No release."))
    demo.rt.store.set_meta(published.REPORT, report.model_dump_json())
    data = demo.get("/api/apps/overview").json()
    listed = data["programs"]
    assert not [p for p in listed if p["id"].startswith("advisories-")]
    advisories = next(p for p in listed if p["id"] == "advisories")
    assert advisories["waiting"] == {
        "version": "99.0.0",
        "status": "found",
        "reasons": [],
        "items": [
            {"adapter": "advisories", "version": "99.0.0", "status": "found",
             "key": "grethel-labs:advisories", "reasons": []},
        ],
    }  # fmt: skip
    assert {"text": "x/y: No release."} in data["problems"]


def test_a_real_review_and_the_fleet_default_show_on_the_page(demo):
    """The way through C's update reviews (`opstend.workloads.reviews`): a review that
    passed is the instance's update, in the form `reviews.store.update_state` gives; the
    rule for new installations is the fleet's."""
    from opstend.workloads.reviews import store as reviews
    from test_update_reviews_api import APP, wait_for

    doc = demo.rt.store.get("workload", APP)
    demo.rt.store.put("workload", APP, {**doc, "updates": "autonomous"})
    assert demo.post(f"/api/workloads/{APP}/reviews").status_code == 200
    review = wait_for(
        lambda: (r := reviews.open_review(demo.rt.store, APP)) and r.state == "passed" and r
    )
    shown = [i for p in demo.get("/api/apps/overview").json()["programs"] for i in p["instances"]]
    (instance,) = [i for i in shown if i["workload"] == APP]
    expected = reviews.update_state(demo.rt.store, APP)
    assert expected is not None and expected["review"] == review.id
    assert instance["update"]["review"] == review.id
    assert instance["update"]["state"] == expected["state"] == "scheduled"
    assert demo.get("/api/apps/overview").json()["update_default"] == "automatic"
    changed = settled(demo, demo.put("/api/apps/update-default", json={"policy": "ask"}))
    assert changed.status_code == 200, changed.text
    assert demo.get("/api/apps/overview").json()["update_default"] == "ask"


def _instance(demo, workload):
    shown = [i for p in demo.get("/api/apps/overview").json()["programs"] for i in p["instances"]]
    (found,) = [i for i in shown if i["workload"] == workload]
    return found


def test_a_held_review_says_why_it_waits(demo):
    """`Instance.update.reasons`: a review that waits shows its reasons, with their kind
    (C's `reviews.store`)."""
    from opstend.workloads.reviews import store as reviews
    from test_update_reviews_api import APP, _takeover, wait_for

    doc = demo.rt.store.get("workload", APP)
    demo.rt.store.put("workload", APP, {**doc, "updates": "autonomous"})
    assert _instance(demo, APP)["update"]["reasons"] == []
    assert demo.post(f"/api/workloads/{APP}/reviews").status_code == 200
    review = wait_for(
        lambda: (r := reviews.open_review(demo.rt.store, APP)) and r.state == "passed" and r
    )
    _takeover(demo.rt, demo, review)
    held = demo.post(f"/api/workloads/{APP}/reviews/{review.id}/plan", json={"action": "hold"})
    assert held.status_code == 200, held.text
    update = _instance(demo, APP)["update"]
    assert update["state"] == "waits" and update["review"] == review.id
    (reason,) = update["reasons"]
    assert reason["kind"] == "held" and reason["text"].startswith("Held by ")


def test_a_failed_update_says_what_failed(demo):
    """A failed update job: one reason, the error of the step that failed, no kind."""
    update = _instance(demo, "push")["update"]
    assert update["state"] == "failed"
    assert update["reasons"] == [{"text": "The trial on a copy did not pass its checks."}]


def test_an_update_without_reasons_has_an_empty_list():
    found = programs.update_of(workload(), OFFER, [], None)
    assert found is not None and found["reasons"] == []


def test_a_variant_names_the_slots_its_adapter_provides(demo):
    """`Variant.provides`: the slots as `/api/catalog/{id}` shows them, [] for none."""
    listed = {p["id"]: p for p in demo.get("/api/apps/overview").json()["programs"]}
    (caddy,) = listed["caddy"]["variants"]
    assert caddy["provides"] == ["public-entry"]
    assert caddy["provides"] == demo.get("/api/catalog/caddy").json()["provides"]
    (whoami,) = listed["whoami"]["variants"]
    assert whoami["provides"] == []
    one = demo.get("/api/apps/programs/caddy").json()
    assert one["variants"][0]["provides"] == ["public-entry"]


def test_the_page_says_when_the_sources_are_looked_at_next(demo):
    """`next_check_at` and `interval_hours` come from following's look schedule
    (`builder.follow.look_state`, `PUT /api/catalog/look`)."""
    from opstend.builder import published

    report = published.kept(demo.rt.store) or published.Report()
    report.checked_at = datetime(2026, 12, 20, 6, 0, tzinfo=UTC)
    demo.rt.store.set_meta(published.REPORT, report.model_dump_json())
    settled(demo, demo.put("/api/catalog/look", json={"interval_hours": 4}))
    data = demo.get("/api/apps/overview").json()
    assert data["interval_hours"] == 4
    assert datetime.fromisoformat(data["next_check_at"]) == report.checked_at + timedelta(hours=4)
    settled(demo, demo.put("/api/catalog/look", json={"interval_hours": None}))
    data = demo.get("/api/apps/overview").json()
    assert (data["interval_hours"], data["next_check_at"]) == (None, None)


@pytest.mark.parametrize("lang", ["en", "de", "fr", "it", "es"])
def test_every_built_in_program_answers_in_every_language(demo, lang):
    """A translation never breaks the page: the overview and every program's page answer
    in each language, with the translated texts (longer than the adapter format allows
    for input, which binds the YAML, not its translation)."""
    assert demo.put("/api/session/lang", json={"lang": lang}).status_code == 200
    answer = demo.get("/api/apps/overview")
    assert answer.status_code == 200, answer.text
    listed = answer.json()["programs"]
    built_in = {p["id"] for p in listed if p["origin"] == "builtin"}
    assert set(demo.rt.catalog) <= {v["adapter"] for p in listed for v in p["variants"]}
    for pid in sorted(built_in):
        one = demo.get(f"/api/apps/programs/{pid}")
        assert one.status_code == 200, (pid, one.text)
    from opstend import i18n

    (inference,) = [p for p in listed if p["id"] == "inference"]
    labels = {v["adapter"]: v["label"] for v in inference["variants"]}
    english = demo.rt.catalog["inference-vulkan"].program.variant
    # In French this label is longer than the 40 characters an author may write.
    assert labels["inference-vulkan"] == i18n.catalog(lang).get(english, english)


def test_fit_names_the_weightiest_reason_first(demo):
    """On a small host without a GPU (2 CPU, 4 GB, like a lab VM) each variant says what
    stops it there, the weightiest first: a missing device before too little memory
    before too little CPU. The CPU needed is the same for every variant there, as an
    application's CPU is a ceiling of at most what the machine may give (`cpu_need`)."""
    fit = demo.get("/api/apps/programs/inference/fit").json()
    why = {v["adapter"]: {r["host"]: r["text"] for r in v["reasons"]} for v in fit["variants"]}
    for gpu in ("inference-gateway-vulkan", "inference-vulkan", "inference-engine-vulkan"):
        assert "gpu" in why[gpu]["edge-01"], why[gpu]["edge-01"]
        assert "gpu" in why[gpu]["nuc-a"], "no GPU there either, though room enough"
    assert "MB memory" in why["inference-gateway"]["edge-01"]
    assert (
        why["inference-gateway-remote"]["edge-01"]
        == "only 0.8 CPU not yet promised to applications, 1.8 needed"
    )


# -- Instance.job ------------------------------------------------------------------------


def titled(state, title, minutes=1):
    return Job(title=title, category="workload", target="workload/who", state=state,
               created_at=NOW - timedelta(minutes=minutes))  # fmt: skip


def test_the_newest_open_job_of_an_instance_is_its_job():
    found = programs.job_of(
        workload(state=WorkloadState.DRAFT),
        [titled(JobState.AWAITING_APPROVAL, "Start Who", 1),
         titled(JobState.SCHEDULED, "Start Who later", 5),
         titled(JobState.FAILED, "Start Who before", 9)],
    )  # fmt: skip
    assert found is not None
    assert (found["state"], found["title"]) == ("awaiting_approval", "Start Who")
    assert set(found) == {"id", "state", "title"}


def test_an_instance_that_does_not_run_shows_the_job_that_ended_without_success():
    w = workload(state=WorkloadState.DRAFT)
    found = programs.job_of(w, [titled(JobState.REJECTED, "Start Who")])
    assert found is not None and found["state"] == "rejected"


def test_a_job_that_succeeded_is_no_news():
    """A stopped instance whose last job (stopping it) succeeded: its own state says all;
    the tile is only pointed at a job that waits or did not go through."""
    stopped = workload(state=WorkloadState.STOPPED)
    assert programs.job_of(stopped, [titled(JobState.SUCCEEDED, "Stop Who")]) is None


def test_a_running_instance_shows_only_an_open_job():
    running = workload()
    assert programs.job_of(running, [titled(JobState.FAILED, "Update Who")]) is None
    found = programs.job_of(running, [titled(JobState.RUNNING, "Back up Who")])
    assert found is not None and found["state"] == "running"


def test_a_previewed_job_or_one_of_another_instance_does_not_count():
    other = titled(JobState.AWAITING_APPROVAL, "Start Other")
    other.target = "workload/other"
    shown = programs.job_of(workload(), [titled(JobState.PREVIEWED, "Start Who"), other])
    assert shown is None


def test_a_sandbox_waiting_for_approval_says_so_until_it_is_rejected(demo):
    request = {"adapter": "whoami", "id": "try", "name": "Try", "environment": "sandbox"}
    started = demo.post("/api/workloads", json=request).json()
    assert started["state"] == "awaiting_approval"

    def shown(path):
        found = [i for p in demo.get(path).json().get("programs", [demo.get(path).json()])
                 for i in p["instances"] if i["workload"] == "try-sbx"]  # fmt: skip
        assert len(found) == 1
        return found[0]

    waiting = shown("/api/apps/overview")
    assert waiting["state"] == "draft"
    assert waiting["job"] == {"id": started["id"], "state": "awaiting_approval",
                              "title": started["title"]}  # fmt: skip
    assert shown("/api/apps/programs/whoami")["job"] == waiting["job"]
    assert (
        demo.post(f"/api/jobs/{started['id']}/reject", json={"reason": "Not now"}).status_code
        == 200
    )
    # Rejected: the draft goes with it (test_rejected_draft), so no tile waits for a job.
    still = [i for p in demo.get("/api/apps/overview").json()["programs"]
             for i in p["instances"] if i["workload"] == "try-sbx"]  # fmt: skip
    assert still == []


def test_the_demo_shows_a_sandbox_waiting_for_approval_and_one_rejected(demo):
    """The page's job states with real demo data (and so in the online demo too)."""
    shown = {
        i["workload"]: i
        for p in demo.get("/api/apps/overview").json()["programs"]
        for i in p["instances"]
    }
    waiting, rejected = shown["speech-try-sbx"], shown["speech-old-sbx"]
    for one in (waiting, rejected):
        assert (one["environment"], one["state"]) == ("sandbox", "draft")
    assert waiting["job"]["state"] == "awaiting_approval"
    assert rejected["job"]["state"] == "rejected"
    assert (
        demo.get(f"/api/jobs/{waiting['job']['id']}").json()["job"]["state"] == "awaiting_approval"
    )
