"""The policy's narrow rule for the update rule `autonomous`: a job a passed review (or
the rule itself, for the review) asks for is approved even where its category waits for
approval. Kill switch, budgets, cooldowns and the window of its true category still
apply; a category that only reports takes nothing over."""

from datetime import UTC, datetime, time, timedelta

import pytest

from opstend.core.policy import Autonomy, Category, Governor, Policy, Verdict
from opstend.core.windows import Window

MONDAY_IN = datetime(2026, 11, 30, 0, 10, tzinfo=UTC)
TUESDAY_OUT = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def governor(level=Autonomy.PROPOSE, kill=False):
    policy = Policy(
        window=Window(days=["mon"], start=time(0, 0), duration_minutes=60, timezone="UTC")
    )
    policy.autonomy[Category.UPGRADE] = level
    policy.kill_switch = kill
    return Governor(policy)


@pytest.mark.parametrize(
    ("level", "kill", "reviewed", "now", "urgent", "verdict"),
    [
        (Autonomy.PROPOSE, False, False, MONDAY_IN, False, Verdict.WAIT_APPROVAL),
        (Autonomy.PROPOSE, False, True, MONDAY_IN, False, Verdict.RUN),
        (Autonomy.PROPOSE, False, True, TUESDAY_OUT, False, Verdict.WAIT_WINDOW),
        (Autonomy.PROPOSE, False, True, TUESDAY_OUT, True, Verdict.RUN),
        (Autonomy.PROPOSE, True, True, MONDAY_IN, False, Verdict.WAIT_APPROVAL),
        (Autonomy.OBSERVE, False, True, MONDAY_IN, False, Verdict.RECORD_ONLY),
        (Autonomy.AUTO, False, True, MONDAY_IN, False, Verdict.RUN),
        (Autonomy.AUTO, False, False, TUESDAY_OUT, False, Verdict.WAIT_WINDOW),
    ],
)
def test_every_combination(level, kill, reviewed, now, urgent, verdict):
    got = governor(level, kill).decide(
        Category.UPGRADE, "w", urgent=urgent, now=now, reviewed=reviewed
    )
    assert got.verdict == verdict


def test_a_reviewed_job_spends_the_budget_of_its_true_category():
    g = governor()
    g.spend(Category.UPGRADE, "w", now=MONDAY_IN)
    later = MONDAY_IN + timedelta(minutes=1)
    assert g.decide(Category.UPGRADE, "w", now=later, reviewed=True).verdict == Verdict.BLOCKED


def test_the_reason_names_the_review():
    got = governor().decide(Category.UPGRADE, "w", now=MONDAY_IN, reviewed=True)
    assert "review" in got.reason.lower()
