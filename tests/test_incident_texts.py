"""Incident texts read as one translated sentence: no "..", no repeated sentence, and no
English left in another language (seen live on the dashboard)."""

from __future__ import annotations

import re

import pytest

from opstend import i18n
from opstend.builder import trial
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, Step
from opstend.core.policy import Category, Governor, Policy
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.selfmanage import backups as planner
from opstend.selfmanage.reconciler import Proposal, Reconciler, both
from opstend.workloads.backups import RestoreTest
from test_backups import NIGHT, app, made

LANGUAGES = i18n.languages()


def sentences(text: str) -> list[str]:
    return [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def check(text: str) -> None:
    for lang in LANGUAGES:
        shown = i18n.localize({"detail": text}, lang)["detail"]
        assert ".." not in shown.replace("...", ""), (lang, shown)
        said = sentences(shown)
        assert len(said) == len(set(said)), (lang, shown)


@pytest.mark.parametrize("lang", LANGUAGES)
def test_a_reason_that_ends_a_sentence_is_not_followed_by_another_full_stop(lang):
    reason = tr(
        "{name} is not mirrored yet; until then the security scan of this host is incomplete.",
        name="Ubuntu",
    )
    joined = both(reason, tr("Retry budget used up."))
    shown = i18n.localize({"d": joined}, lang)["d"]
    assert ".." not in shown, shown
    # A reason without a full stop still gets one.
    plain = i18n.localize({"d": both("disk full", tr("Retry budget used up."))}, lang)["d"]
    assert plain.startswith("disk full. ") or plain.startswith("disk full."), plain


def test_an_ellipsis_stays():
    assert i18n.render({"t": "{what}. {then}", "p": {"what": "Wait…", "then": "Go"}}) == (
        "Wait… Go"
    )
    assert i18n.render({"t": "{a}.", "p": {"a": "x"}}) == "x."


async def blocked_incident(reason: str) -> str:
    """The incident of a proposal whose retry budget is used up."""
    registry = ActionRegistry()
    engine = Engine(Store(), AuditLog(), registry)
    governor = Governor(Policy())
    for _ in range(governor.policy.budget.max_actions):
        governor.spend(Category.RESTART, "workload/notes", NIGHT)
    reconciler = Reconciler(governor, engine)
    p = Proposal(
        Category.RESTART,
        "workload/notes",
        tr("Restart {name}", name="Notes"),
        reason,
        [Step(action="workload.restart", params={"workload": "notes"})],
        key="restart:notes",
    )
    (incident,) = await reconciler.act([p], NIGHT)
    assert incident.state == "needs_operator"
    return incident.detail


async def test_a_blocked_incident_says_needs_you_only_once():
    """The state beside the incident says "Needs you"; the text does not repeat it."""
    detail = await blocked_incident(tr("The automation rules decide whether OpsTend does it."))
    check(detail)
    for lang in LANGUAGES:
        shown = i18n.localize({"d": detail}, lang)["d"].lower()
        state = i18n.translate("Needs you", lang).lower()
        assert state not in shown, (lang, shown)


async def test_an_incident_only_a_person_can_sort_out_does_not_repeat_needs_you():
    reconciler = Reconciler(Governor(Policy()), Engine(Store(), AuditLog(), ActionRegistry()))
    p = Proposal(
        Category.BACKUP,
        "workload/notes",
        tr("Restart {name}", name="Notes"),
        tr("Within policy."),
        [],
    )
    (incident,) = await reconciler.act([p], NIGHT)
    assert incident.state == "needs_operator"
    assert str(incident.detail) == "Within policy."


def failed_restore(detail: str):
    record = made("scheduled", 0)
    record.restore_test = RestoreTest(ok=False, at=record.created_at, detail=detail)
    record.restore_test.remember_texts("detail")
    docs = [record.model_dump(mode="json")]
    found = planner.propose([app().model_dump(mode="json")], docs, NIGHT, "Europe/Berlin", str)
    return next(p for p in found if p.key == "restore-test:notes")


def test_a_failed_restore_test_is_told_in_the_readers_language():
    """Seen live: the German dashboard showed this sentence in English."""
    p = failed_restore(
        tr(
            "The volume {name}, which holds downloads, could not be copied for the test: {error}",
            name="models",
            error="[Errno 104] Connection reset by peer",
        )
    )
    german = i18n.localize({"d": p.reason}, "de")["d"]
    assert german.startswith("Das Volume models"), german
    assert "[Errno 104] Connection reset by peer" in german  # the details stay as they are


def test_an_error_that_is_not_ours_is_shown_only_as_details():
    p = failed_restore("ConnectionResetError: peer went away")
    for lang in LANGUAGES:
        shown = i18n.localize({"d": p.reason}, lang)["d"]
        assert shown != "ConnectionResetError: peer went away"
        assert shown.endswith("ConnectionResetError: peer went away"), shown


def test_an_exception_keeps_its_translatable_text():
    ours = RuntimeError(tr("Forwarder {name} is missing", name="x-in-1"))
    assert isinstance(i18n.said(ours), i18n.I18nStr)
    assert i18n.said(ours).template == "Forwarder {name} is missing"
    theirs = OSError(104, "Connection reset by peer")
    assert i18n.said(theirs) == str(theirs)
    assert len(i18n.said(ValueError("x" * 5000), 300)) == 300


async def test_a_sandbox_that_did_not_start_keeps_the_reason_translatable():
    class Runner:
        async def run(self, argv, check=True, **kwargs):
            from opstend.adapters.runner import Result

            return Result(argv, 0, "", "")

    reason = tr("Forwarder {name} is missing", name="x-in-1")
    outcome = await trial.failed(app(), Runner(), [], reason)  # type: ignore[arg-type]
    assert isinstance(outcome.error, i18n.I18nStr)
