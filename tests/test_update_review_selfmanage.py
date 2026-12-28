"""Self-management under the update rule `autonomous`: an offer is reviewed first, a
passed review is taken over by its true category, approved by the policy's rule for the
review (docs/design-autonomous-updates.md, "The plan and the takeover")."""

import pytest

from opstend.core.policy import Category
from opstend.selfmanage import app_updates as planner
from opstend.selfmanage import autonomous
from opstend.workloads.reviews.model import new_review
from opstend.workloads.updates import AppUpdates, Failure, ImageUpdate
from test_backups import app

NEW = "ghcr.io/acme/notes:2.2"


def news(kind="patch", failed=False):
    item = ImageUpdate(service="web", current="ghcr.io/acme/notes:2.1", candidate=NEW, kind=kind)
    found = AppUpdates(id="notes", items=[item])
    if failed:
        found.failed[f"web {NEW}"] = Failure(reason="boom")
    return found.model_dump(mode="json")


def plan(found, reviews=(), reviews_ok=True, **changes):
    docs = [app(**{"updates": "autonomous", **changes}).model_dump(mode="json")]
    return planner.propose(
        docs, [found], str, reviews=[r.model_dump(mode="json") for r in reviews],
        reviews_ok=reviews_ok,
    )  # fmt: skip


def review(kind="patch", state="running"):
    r = new_review("notes", kind, "2.1", "2.2", {"web": NEW})
    r.state = state
    return r


def test_an_offer_is_reviewed_first():
    [p] = plan(news("patch"))
    # Its backup stops the application for a moment: in the window, like the takeover.
    assert p.reviewed and not p.ask and not p.urgent
    assert p.steps[0].action == "app.update.review"
    assert p.steps[0].params["review"] == review().id
    assert p.steps[0].params["kind"] == "patch"
    assert p.category == Category.PATCH and p.budget == "app-review:notes"


def test_a_newer_version_is_reviewed_under_the_upgrade_category():
    [p] = plan(news("minor"))
    assert p.category == Category.UPGRADE and p.steps[0].params["kind"] == "minor"


def test_a_major_version_only_with_its_switch():
    assert plan(news("major")) == []
    [p] = plan(news("major"), update_options={"majors": True})
    assert p.steps[0].params["kind"] == "major"


def test_nothing_while_the_review_runs():
    assert plan(news(), [review(state="running")]) == []


def test_a_passed_review_is_taken_over_by_its_true_category():
    [p] = plan(news("minor"), [review("minor", "passed")])
    assert p.steps[0].action == "workload.update"
    assert p.steps[0].params == {"workload": "notes", "images": {"web": NEW},
                                 "review": review().id}  # fmt: skip
    assert p.category == Category.UPGRADE and p.reviewed and not p.ask and not p.urgent
    assert p.key == f"app-update-review:{review().id}" and p.budget == "app-update:notes"


def test_a_waiting_or_failed_review_needs_a_person():
    for state in ("waits", "failed", "taken_back"):
        [p] = plan(news(), [review(state=state)])
        assert not p.steps and not p.reviewed, state


def test_taken_over_or_cancelled_reviews_propose_nothing_again():
    assert plan(news(), [review(state="taken_over")]) == []
    assert plan(news(), [review(state="cancelled")]) == []


def test_a_version_that_did_not_work_is_not_reviewed_again():
    [p] = plan(news(failed=True))
    assert not p.steps


def test_a_version_that_could_not_be_tried_too_often_is_not_reviewed_again():
    found = news()
    found["interrupted"] = {f"web {NEW}": {"reason": "b stayed away.", "count": 2}}
    [p] = plan(found)
    assert p.steps[0].action == "app.update.review"
    found["interrupted"][f"web {NEW}"]["count"] = 3
    [p] = plan(found)
    assert not p.steps and p.reason.startswith("b stayed away.")
    # A review that passed since is taken over all the same.
    assert plan(found, [review(state="passed")])[0].steps


def test_while_a_node_is_behind_the_rule_works_as_automatic():
    [p] = plan(news("patch"), reviews_ok=False)
    assert p.steps[0].action == "workload.update" and not p.reviewed
    assert p.category == Category.PATCH


def test_a_takeover_that_fixes_advisories_is_a_security_update():
    from opstend.workloads.upstream import AppNotes, Offered

    notes = AppNotes(id="notes", offered=[Offered(service="web", candidate=NEW, fixes=["GHSA-1"])])
    docs = [app(updates="autonomous").model_dump(mode="json")]
    [p] = planner.propose(
        docs, [news("patch")], str, notes=[notes.model_dump(mode="json")],
        reviews=[review("patch", "passed").model_dump(mode="json")], reviews_ok=True,
    )  # fmt: skip
    assert p.security and "GHSA-1" in p.reason


def test_the_approval_rests_only_on_a_stored_review_of_exactly_these_bytes():
    moved = "ghcr.io/acme/notes:2.2@sha256:" + "e" * 64
    item = ImageUpdate(service="web", current="ghcr.io/acme/notes:2.1", candidate=moved,
                       kind="patch")  # fmt: skip
    found = AppUpdates(id="notes", items=[item]).model_dump(mode="json")
    # The review passed for other bytes: the new ones are reviewed first, nothing taken over.
    [p] = plan(found, [review("patch", "passed")])
    assert p.steps[0].action == "app.update.review"
    assert p.steps[0].params["images"] == {"web": moved}


def test_kill_switch_and_observe_stop_reviews_and_takeovers():
    from opstend.core.policy import Autonomy, Governor, Policy, Verdict

    start = plan(news("patch"))[0]
    takeover = plan(news("patch"), [review("patch", "passed")])[0]
    policy = Policy()
    policy.kill_switch = True
    for p in (start, takeover):
        got = Governor(policy).decide(p.category, p.budget, urgent=p.urgent, reviewed=p.reviewed)
        assert got.verdict == Verdict.WAIT_APPROVAL
    policy = Policy()
    policy.autonomy[Category.PATCH] = Autonomy.OBSERVE
    for p in (start, takeover):
        got = Governor(policy).decide(p.category, p.budget, urgent=p.urgent, reviewed=p.reviewed)
        assert got.verdict == Verdict.RECORD_ONLY


def test_the_review_carries_the_category_of_its_takeover():
    [p] = plan(news("patch"))
    assert p.steps[0].params["category"] == "patch"
    [p] = plan(news("minor"))
    assert p.steps[0].params["category"] == "upgrade"


def test_an_image_fix_beside_an_adapter_update_is_reviewed_on_its_own():
    from opstend.core.jobs import Step
    from opstend.workloads.redefine import AdapterUpdate

    db = ImageUpdate(service="db", current="postgres:17.1", candidate="postgres:17.2",
                     kind="patch")  # fmt: skip
    web = ImageUpdate(service="web", current="ghcr.io/acme/notes:2.1", candidate=NEW,
                      kind="patch")  # fmt: skip
    found = AppUpdates(id="notes", items=[web, db])
    offer = AdapterUpdate(current="1.0.0", version="1.1.0", images={"web": NEW}, asks=True)
    redefined = {
        "workload": "notes",
        "offer": offer,
        "curated": False,
        "steps": [Step(action="workload.redefine", params={"workload": "notes"})],
    }
    w = app(updates="autonomous", services=[
        {"name": "web", "image": "ghcr.io/acme/notes:2.1"},
        {"name": "db", "image": "postgres:17.1"}])  # fmt: skip
    got = autonomous.propose(w, found, redefined, [], str)
    reviewed = [p.steps[0].params for p in got]
    assert [x["adapter"] for x in reviewed] == ["1.1.0", ""]
    assert reviewed[1]["images"] == {"db": "postgres:17.2"}  # not the one the adapter covers


def test_a_review_passed_with_an_adapted_adapter_takes_over_that_version():
    from opstend.workloads.reviews.model import AdapterChange

    passed = review("minor", "passed")
    passed.adapter = AdapterChange(version="1.4.0+zorec.1", pending=f"{passed.id}:1", drafts=1)
    [p] = plan(news("minor"), [passed])
    assert p.steps[0].params == {"workload": "notes", "images": {"web": NEW},
                                 "review": passed.id, "adapter": "1.4.0+zorec.1"}  # fmt: skip


def test_a_passed_adapter_update_whose_images_stay_names_its_versions():
    # Seen in the live test: "Reason: The review passed: ." for an adapter update that
    # keeps the images; the reason names the adapter versions instead.
    from opstend.core.jobs import Step
    from opstend.workloads.redefine import AdapterUpdate

    offer = AdapterUpdate(current="1.0.0", version="1.4.0", images={}, asks=True)
    redefined = {
        "workload": "notes",
        "offer": offer,
        "curated": False,
        "steps": [Step(action="workload.redefine", params={"workload": "notes"})],
    }
    passed = new_review("notes", "adapter", "1.0.0", "1.4.0", {}, "1.4.0")
    passed.state = "passed"
    w = app(updates="autonomous")
    [p] = autonomous.propose(w, None, redefined, [passed.model_dump(mode="json")], str)
    assert p.key == f"app-update-review:{passed.id}"
    assert str(p.reason) == "The review passed: 1.0.0 → 1.4.0."


@pytest.mark.parametrize("updates", ["autonomous", "automatic"])
def test_only_autonomous_names_the_tried_images_in_the_takeover(updates):
    from opstend.core.jobs import Step
    from opstend.workloads.redefine import AdapterUpdate

    offer = AdapterUpdate(current="1.0.0", version="1.1.0", images={"web": NEW})
    redefined = {
        "workload": "notes",
        "offer": offer,
        "curated": False,
        "steps": [Step(action="workload.update",
                       params={"workload": "notes", "images": {"web": NEW}, "adapter": "1.1.0"})],
    }  # fmt: skip
    passed = new_review("notes", "adapter", "1.0.0", "1.1.0", {"web": NEW}, "1.1.0")
    passed.state = "passed"
    passed.tried, passed.basis = {"web": "sha256:" + "d" * 64}, "b" * 64
    got = autonomous.propose(
        app(updates=updates), None, redefined, [passed.model_dump(mode="json")], str
    )
    [params] = [s.params for p in got for s in p.steps if s.action == "workload.update"]
    if updates == "autonomous":
        assert params["tried"] == passed.tried and params["basis"] == passed.basis
    else:
        assert "tried" not in params and "basis" not in params
