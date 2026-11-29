"""What self-management wants to do."""

from __future__ import annotations

from dataclasses import dataclass

from opstend.core.jobs import Step
from opstend.core.policy import Category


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
