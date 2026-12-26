"""What self-management wants to do."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from opstend.core.jobs import Step
from opstend.core.models import Finding
from opstend.core.policy import Category

if TYPE_CHECKING:
    from opstend.selfmanage.security_timing import Timing


# The job key of the proposal to update OpsTend itself (selfmanage.own_update). Here, so
# that the notifications can tell it apart.
OWN_UPDATE_KEY = "opstend-update:"


@dataclass
class Proposal:
    category: Category
    target: str
    title: str
    reason: str
    steps: list[Step]
    urgent: bool = False
    key: str = ""
    budget: str = ""  # what shares retries and pauses; the target when empty
    ask: bool = False  # a person has to approve, whatever the policy says
    # A security update: the setting for security updates decides `urgent` from the
    # findings it fixes (see selfmanage.security_timing).
    security: bool = False
    fixes: list[Finding] = field(default_factory=list)
    timing: Timing | None = None  # how that setting decided
    note: str = ""  # a last sentence for the reason, after the rule that decided when
    # A job of the update rule `autonomous` (a review, or the takeover of one that passed):
    # the policy approves it where its category waits for approval (`Governor.decide`).
    reviewed: bool = False
