"""Self-management under the update rule `autonomous`: an offer is reviewed first, a
passed review is taken over by its true category, approved by the policy's rule for the
review (docs/design-autonomous-updates.md, "The plan and the takeover")."""

from opstend.core.policy import Category
from opstend.selfmanage import app_updates as planner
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
    assert p.reviewed and not p.ask and p.urgent  # touches nothing: not in the window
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
