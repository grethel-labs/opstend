"""What is inside a newly offered image is checked when it is offered, and the preview of
the update says it (#231, #232)."""

import asyncio
import json
import logging
from datetime import timedelta

import pytest

from opstend import agent, i18n
from opstend.adapters.runner import Result
from opstend.builder.image import KIND as BUILT_KIND
from opstend.builder.image import BuiltImage
from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import utcnow
from opstend.core.policy import Governor, Policy
from opstend.security import candidates, imagechecks, scanner_trust
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.workloads import updates
from test_image_checks import APP, TOKEN, trivy_report
from test_vulnerability_data import rt  # noqa: F401

OLD = "sha256:" + "1" * 64
NEW = "sha256:" + "2" * 64
CANDIDATE = f"docker.io/library/blog:1.1@{NEW}"
PULLED = f"docker.io/library/blog@{NEW}"
ID = "7" * 64  # what the scanner's report says it read


class Host:
    """A machine that has no image until it pulls it."""

    def __init__(self, report=None, code=0):
        self.report, self.code = report, code
        self.images: set[str] = set()
        self.calls: list[list[str]] = []
        self.running = self.most = 0
        self.gate: asyncio.Event | None = None

    async def run(self, argv, *, check=True, timeout=None, input_data=None, **_):
        agent.check(argv)
        self.calls.append(list(argv))
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0 if argv[3] in self.images or "trivy" in argv[3] else 1, "", "")
        if argv[:2] == ["podman", "pull"]:
            self.images.add(argv[-1])
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "rm"]:
            self.images.discard(argv[-1])
            return Result(argv, 0, "", "")
        if argv[:3] == ["podman", "image", "inspect"]:
            return Result(argv, 0, f"sha256:{ID} linux/amd64", "")
        if argv[:2] == ["podman", "run"]:
            self.running += 1
            self.most = max(self.most, self.running)
            if self.gate:
                await self.gate.wait()
            await asyncio.sleep(0)
            self.running -= 1
            body = json.dumps(self.report) if self.report is not None else ""
            return Result(argv, self.code, body, "boom")
        return Result(argv, 0, "", "")

    def pulls(self):
        return [c[-1] for c in self.calls if c[:2] == ["podman", "pull"]]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    imagechecks._reused.clear()
    monkeypatch.setattr(scanner_trust, "assess", lambda *a, **k: scanner_trust.Status("verified"))
    yield
    imagechecks._reused.clear()


def offered(*candidates_, adapter_digests=None, wid="blog"):
    items = [
        {"service": "app", "current": f"docker.io/library/blog:1.0@{OLD}", "candidate": c,
         "kind": "minor"}
        for c in candidates_
    ]  # fmt: skip
    return updates.AppUpdates(id=wid, items=items, adapter_digests=adapter_digests or {})


def setup(rt, host, *found, wid="blog"):  # noqa: F811
    rt.machine_host = host
    rt.machines["linux:pi"].runner = host
    rt.store.put("workload", wid, {**APP, "id": wid, "host_id": "linux:pi"})
    for doc in found or [offered(CANDIDATE, wid=wid)]:
        rt.store.put("app_update", doc.id, doc.model_dump(mode="json"))


def stored(rt, wid="blog"):  # noqa: F811
    return rt.store.get("app_update", wid)["checks"]


async def test_a_new_digest_is_checked_and_only_the_reduced_result_stays_on_the_offer(rt):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host)
    await candidates.check_offer(rt, "blog")
    found = stored(rt)[CANDIDATE]
    assert found["image_id"] == ID and len(found["secrets"]) == 3 and not found["error"]
    assert TOKEN not in json.dumps(rt.store.get("app_update", "blog"))
    assert host.pulls() == [PULLED]
    # What was loaded for the check does not stay on the host.
    assert PULLED not in host.images


async def test_an_image_the_host_already_had_is_not_removed(rt):  # noqa: F811
    host = Host(trivy_report())
    host.images.add(PULLED)
    setup(rt, host)
    await candidates.check_offer(rt, "blog")
    assert PULLED in host.images and not host.pulls()


async def test_a_checked_digest_is_not_loaded_again_by_any_application(rt):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host, offered(CANDIDATE), offered(CANDIDATE, wid="other"))
    rt.store.put("workload", "other", {**APP, "id": "other", "host_id": "linux:pi"})
    await candidates.check_offer(rt, "blog")
    await candidates.check_offer(rt, "blog")
    await candidates.check_offer(rt, "other")
    assert host.pulls() == [PULLED]
    assert stored(rt, "other")[CANDIDATE]["secrets"] == stored(rt)[CANDIDATE]["secrets"]


async def test_a_new_look_keeps_what_was_checked_and_drops_what_is_no_longer_offered():
    class Registry:
        async def tags(self, image):
            return ["1.0", "1.1"]

        async def digest(self, image):
            return NEW

    w = updates.Workload.model_validate(
        {**APP, "services": [{"name": "app", "image": f"docker.io/library/blog:1.0@{OLD}"}]}
    )
    previous = offered(CANDIDATE)
    previous.checks = {
        CANDIDATE: candidates.ImageCheck(image_id=ID),
        "docker.io/library/blog:0.9@" + OLD: candidates.ImageCheck(image_id=ID),
    }
    found = await updates.find(w, "minor", Registry(), Host(), previous)
    assert list(found.checks) == [CANDIDATE]


async def test_images_of_a_new_adapter_version_named_by_tag_are_checked_by_their_digest(rt):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host, offered(adapter_digests={"docker.io/library/blog:2": NEW}))
    await candidates.check_offer(rt, "blog")
    assert list(stored(rt)) == [PULLED]


async def test_a_check_that_fails_is_a_gap_and_is_tried_again(rt):  # noqa: F811
    host = Host(None, code=1)
    setup(rt, host)
    await candidates.check_offer(rt, "blog")
    assert stored(rt)[CANDIDATE]["error"]
    host.report, host.code = trivy_report(), 0
    await candidates.check_offer(rt, "blog")
    assert not stored(rt)[CANDIDATE]["error"]


async def test_a_scanner_that_is_not_trusted_runs_nothing(rt, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        scanner_trust, "assess", lambda *a, **k: scanner_trust.Status("revoked", reason="bad")
    )
    host = Host(trivy_report())
    setup(rt, host)
    await candidates.check_offer(rt, "blog")
    assert not host.calls and "bad" in stored(rt)[CANDIDATE]["error"]


async def test_one_host_never_checks_two_images_at_once(rt):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host, offered(CANDIDATE), offered(f"docker.io/library/x:2@{OLD}", wid="other"))
    rt.store.put("workload", "other", {**APP, "id": "other", "host_id": "linux:pi"})
    await asyncio.gather(candidates.check_offer(rt, "blog"), candidates.check_offer(rt, "other"))
    assert host.most == 1


async def test_the_check_runs_in_the_background_is_held_and_can_be_cancelled(rt):  # noqa: F811
    host = Host(trivy_report())
    host.gate = asyncio.Event()
    setup(rt, host)
    candidates.start(rt, "blog")
    candidates.start(rt, "blog")
    held = [t for t in rt._tasks if not t.done()]
    assert len(held) == 1
    for _ in range(50):
        await asyncio.sleep(0.01)
    held[0].cancel()
    await asyncio.gather(held[0], return_exceptions=True)
    assert not rt._tasks and not rt.store.get("app_update", "blog")["checks"]
    assert PULLED not in host.images
    # A check that was cut off is simply done again.
    host.gate = None
    await candidates.check_offer(rt, "blog")
    assert stored(rt)[CANDIDATE]["image_id"] == ID


async def test_an_error_of_the_background_check_goes_to_the_log(rt, monkeypatch, caplog):  # noqa: F811
    async def broken(*_):
        raise ValueError("broken")

    monkeypatch.setattr(candidates, "check_offer", broken)
    with caplog.at_level(logging.WARNING):
        candidates.start(rt, "blog")
        for _ in range(3):
            await asyncio.sleep(0)
    assert "broken" in caplog.text and not rt._tasks


async def test_the_demo_checks_nothing(rt):  # noqa: F811
    rt.demo = True
    candidates.start(rt, "blog")
    assert not rt._tasks


# --- what the preview says -------------------------------------------------------------


def said(rt, images=None):  # noqa: F811
    return candidates.described(
        rt.store, {"workload": "blog", "images": images or {"app": CANDIDATE}}
    )


async def test_the_preview_names_rule_place_severity_and_artifact_but_no_value(rt):  # noqa: F811
    setup(rt, Host(trivy_report()))
    await candidates.check_offer(rt, "blog")
    text = " ".join(said(rt))
    for part in ("app", "github-pat", "aws-access-key-id", ID[:12], NEW[7:19], "critical"):
        assert part in text
    assert TOKEN not in text
    assert "DS-0031" in text


async def test_the_preview_says_what_the_deployment_overrides_and_what_is_missing(rt):  # noqa: F811
    report = {
        "Metadata": {"ImageID": f"sha256:{ID}", "ImageConfig": {"history": []}},
        "Results": [{"Target": "x", "Misconfigurations": [
            {"ID": "DS-0026", "Title": "No HEALTHCHECK defined", "Severity": "LOW"},
        ]}],
    }  # fmt: skip
    setup(rt, Host(report))
    await candidates.check_offer(rt, "blog")
    text = " ".join(said(rt))
    assert "no embedded secrets" in text
    assert "DS-0026" in text and "low, overridden by the deployment" in text
    assert "no build history" in text


async def test_the_preview_says_when_nothing_is_known(rt):  # noqa: F811
    setup(rt, Host(None, code=1))
    assert "was not checked yet" in " ".join(said(rt))
    await candidates.check_offer(rt, "blog")
    assert "was not checked: " in " ".join(said(rt))
    # A release built from source has no image yet: its text already says it is built.
    assert said(rt, {"app": "localhost/opstend-built/x/app:abc"}) == []


async def test_the_preview_of_the_update_job_says_it_in_every_language(rt):  # noqa: F811
    setup(rt, Host(trivy_report()))
    await candidates.check_offer(rt, "blog")
    action = rt.engine.registry.get("workload.update")
    params = {"workload": "blog", "images": {"app": CANDIDATE}}
    text = await action.preview(params, None)
    assert "github-pat" in text and text.startswith("Update Blog")
    german = i18n.render(text.meta(), "de")
    assert german != text and "github-pat" in german and "embedded secrets" not in german


async def test_why_a_check_did_not_run_is_told_in_the_readers_language(rt):  # noqa: F811
    setup(rt, Host(None, code=1))
    await candidates.check_offer(rt, "blog")
    (line,) = said(rt)
    german = i18n.render(line.meta(), "de")
    assert german != line and "was not checked" not in german and ".." not in german
    assert line.split(": ", 1)[1].split(":")[0] not in german


# --- what OpsTend proposes itself waits for the check, but not for ever (#231) -----------


def proposed(rt, now=None):  # noqa: F811
    running = {"name": "app", "image": f"docker.io/library/blog:1.0@{OLD}"}
    w = rt.store.get("workload", "blog")
    rt.store.put("workload", "blog", {**w, "state": "running", "services": [running]})
    obs = Observations(
        workloads=[rt.store.get("workload", "blog")], app_updates=rt.store.list("app_update")
    )
    found = Reconciler(Governor(Policy()), rt.engine).propose(obs, now)
    return [p for p in found if any(s.action == "workload.update" for s in p.steps)]


async def test_a_new_offer_says_until_when_its_check_is_awaited():
    class Registry:
        async def tags(self, image):
            return ["1.0", "1.1"]

        async def digest(self, image):
            return NEW

    w = updates.Workload.model_validate(
        {**APP, "services": [{"name": "app", "image": f"docker.io/library/blog:1.0@{OLD}"}]}
    )
    found = await updates.find(w, "minor", Registry(), Host())
    wait = (found.checking_until - found.checked_at).total_seconds()
    assert 0 < wait <= candidates.LIMIT_SECONDS + 1
    found.checks = {CANDIDATE: candidates.ImageCheck(image_id=ID)}
    again = await updates.find(w, "minor", Registry(), Host(), found)
    assert again.checking_until is None


async def test_the_proposal_waits_for_the_check_and_then_carries_its_result(rt):  # noqa: F811
    host = Host(trivy_report())
    doc = offered(CANDIDATE)
    doc.checking_until = utcnow() + timedelta(seconds=candidates.LIMIT_SECONDS)
    setup(rt, host, doc)
    assert proposed(rt) == []
    await candidates.check_offer(rt, "blog")
    (proposal,) = proposed(rt)
    text = await rt.engine.registry.get("workload.update").preview(proposal.steps[0].params, None)
    assert "github-pat" in text


async def test_a_check_that_never_ends_does_not_hold_the_proposal_back(rt):  # noqa: F811
    doc = offered(CANDIDATE)
    doc.checking_until = utcnow() - timedelta(seconds=1)
    setup(rt, Host(), doc)
    assert len(proposed(rt)) == 1


async def test_a_check_that_broke_releases_the_proposal(rt, monkeypatch):  # noqa: F811
    async def broken(*_):
        raise ValueError("broken")

    doc = offered(CANDIDATE)
    doc.checking_until = utcnow() + timedelta(seconds=candidates.LIMIT_SECONDS)
    setup(rt, Host(), doc)
    monkeypatch.setattr(candidates, "_check", broken)
    with pytest.raises(ValueError):
        await candidates.check_offer(rt, "blog")
    assert len(proposed(rt)) == 1


async def test_an_offer_that_arrives_during_a_check_is_checked_before_anything_is_released(rt):  # noqa: F811
    host = Host(trivy_report())
    host.gate = asyncio.Event()
    doc = offered(CANDIDATE)
    doc.checking_until = utcnow() + timedelta(seconds=candidates.LIMIT_SECONDS)
    setup(rt, host, doc)
    candidates.start(rt, "blog")
    (task,) = rt._tasks
    for _ in range(50):
        await asyncio.sleep(0.01)
    newer = f"docker.io/library/blog:1.2@{OLD}"
    found = offered(newer)
    found.checking_until = utcnow() + timedelta(seconds=candidates.LIMIT_SECONDS)
    rt.store.put("app_update", "blog", found.model_dump(mode="json"))
    candidates.start(rt, "blog")  # one is running: it has to see the new offer itself
    assert proposed(rt) == []
    host.gate.set()
    await task
    assert stored(rt)[newer]["image_id"] == ID
    assert not rt.store.get("app_update", "blog")["checking_until"]


def job_on(rt, state, images, target="workload/blog"):  # noqa: F811
    step = Step(action="workload.update", params={"workload": "blog", "images": images})
    job = Job(title="Update", category="deploy", target=target, steps=[step], state=state,
              requested_by="admin")  # fmt: skip
    rt.store.put("job", job.id, job.model_dump(mode="json"))


@pytest.mark.parametrize("state", [JobState.SCHEDULED, JobState.RUNNING, JobState.VERIFYING])
async def test_the_image_of_an_open_update_is_not_taken_away_under_it(rt, state):  # noqa: F811
    """The job loaded the image and has no container of it yet: Podman would let it go."""
    host = Host(trivy_report())
    setup(rt, host)
    job_on(rt, state, {"app": CANDIDATE}, target="workload/other")
    await candidates.check_offer(rt, "blog")
    assert PULLED in host.images and stored(rt)[CANDIDATE]["image_id"] == ID


async def test_any_open_job_of_the_application_keeps_what_was_loaded(rt):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host)
    job_on(rt, JobState.RUNNING, {})
    await candidates.check_offer(rt, "blog")
    assert PULLED in host.images


@pytest.mark.parametrize("state", [JobState.AWAITING_APPROVAL, JobState.SUCCEEDED])
async def test_a_job_that_is_not_under_way_keeps_nothing(rt, state):  # noqa: F811
    host = Host(trivy_report())
    setup(rt, host)
    job_on(rt, state, {"app": CANDIDATE})
    await candidates.check_offer(rt, "blog")
    assert PULLED not in host.images


async def test_the_preview_of_a_built_image_says_what_the_build_checked(rt):  # noqa: F811
    ref = f"localhost/opstend-built/blog-app:d203a64f5eee@sha256:{ID}"
    assert "was not checked yet" in " ".join(said(rt, {"app": ref}))  # no record of it
    record = BuiltImage(
        id=ID,
        image_id=f"sha256:{ID}",
        image="localhost/opstend-built/blog-app:d203a64f5eee",
        adapter="blog",
        service="app",
        repository="https://github.com/acme/blog",
        commit="d" * 40,
        secrets=[],
        config=[{"id": "DS-0026", "title": "No HEALTHCHECK defined", "severity": "LOW"}],
    )

    async def kept(**changes):
        data = record.model_copy(update=changes).model_dump(mode="json")
        await rt.write({"op": "put", "kind": BUILT_KIND, "id": ID, "data": data})
        return " ".join(said(rt, {"app": ref}))

    text = await kept()
    assert "no embedded secrets" in text and "DS-0026" in text
    assert "not checked" not in text and "no build history" not in text
    found = {"rule": "github-pat", "title": "Token", "severity": "CRITICAL", "location": "/app"}
    assert "github-pat" in await kept(secrets=[found])
    assert "was not checked: it broke" in await kept(secrets=None, checks_error="it broke")
