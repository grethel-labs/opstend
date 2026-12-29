"""The verdict of a review, by fixed rules. A model reads, proposes probes, explains and
drafts; it cannot pass an update on its word: these rules decide from what the steps
found."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from opstend.i18n import joined, tr
from opstend.workloads.models import UpdateOptions
from opstend.workloads.reviews.model import Finding, Reason, ReviewState

RANK = {"low": 0, "medium": 1, "high": 2, "critical": 3}
THRESHOLD = "high"


@dataclass(frozen=True)
class NewFinding:
    """A security finding the new version has and the running one has not."""

    id: str
    severity: str
    exploited: bool  # known to be exploited (KEV)


@dataclass(frozen=True)
class Facts:
    trial: Literal["ok", "failed", "none"]
    checks_ok: bool
    probes_ok: bool
    probes_explained: bool = False  # the probes differ only as the release notes say
    wider: list[str] = field(default_factory=list)  # what it may do more (redefine.widens)
    major: bool = False
    manual_steps: list[str] = field(default_factory=list)
    new_required_settings: list[str] = field(default_factory=list)
    unread: list[str] = field(default_factory=list)  # release notes not read in full
    new_findings: list[NewFinding] = field(default_factory=list)
    no_trial: str = ""  # why no trial on a copy was possible


def _serious(f: NewFinding, threshold: str) -> bool:
    return f.exploited or RANK.get(f.severity, 0) >= RANK.get(threshold, RANK[THRESHOLD])


def growth(facts: Facts) -> Finding | None:
    """What a version taken over by the switch *also when it may do more* may do more:
    the report and the notification name it."""
    if not facts.wider:
        return None
    return Finding(
        text=tr("It may do more than the running version: {what}.", what="; ".join(facts.wider)),
        level="attention",
        growth=True,
    )


def decide(
    facts: Facts, options: UpdateOptions, threshold: str = THRESHOLD
) -> tuple[ReviewState, list[Reason]]:
    failed: list[Reason] = []
    if facts.trial == "failed":
        failed.append(
            Reason(
                kind="failed_trial", text=tr("The new version did not work on a copy of the data.")
            )
        )
    elif facts.trial == "ok" and not facts.checks_ok:
        failed.append(
            Reason(kind="failed_check", text=tr("A check of the application failed on the copy."))
        )
    elif facts.trial == "ok" and not facts.probes_ok and not facts.probes_explained:
        failed.append(
            Reason(
                kind="failed_probe",
                text=tr("A probe failed on the copy that works on the running version."),
            )
        )
    if failed:
        return ReviewState.FAILED, failed
    waits: list[Reason] = []
    if facts.trial == "none":
        waits.append(
            Reason(
                kind="no_trial",
                text=tr("No trial on a copy was possible: {reason}", reason=facts.no_trial),
            )
        )
    if facts.wider and not options.wider_rights:
        waits.append(
            Reason(
                kind="wider_rights",
                text=tr(
                    "It may do more than the running version: {what}.", what="; ".join(facts.wider)
                ),
            )
        )
    if facts.major and not options.majors:
        waits.append(Reason(kind="major", text=tr("It is a new major version.")))
    waits += [
        Reason(kind="manual_step", text=tr("The release notes name a step by hand: {step}", step=s))
        for s in facts.manual_steps
    ]
    waits += [
        Reason(
            kind="new_setting",
            text=tr("It needs a new setting without a default: {setting}", setting=s),
        )
        for s in facts.new_required_settings
    ]
    # Not a kind of its own: a node that is behind could not read it.
    waits += [Reason(kind="other", text=text) for text in facts.unread]
    serious = [f for f in facts.new_findings if _serious(f, threshold)]
    if serious:
        waits.append(Reason(kind="finding", text=tr(
            "Its images have new security findings: {findings}",
            findings=joined(
                tr("{id} ({severity}, known to be exploited)", id=f.id, severity=f.severity)
                if f.exploited
                else tr("{id} ({severity})", id=f.id, severity=f.severity)
                for f in serious
            ),
        )))  # fmt: skip
    if waits:
        return ReviewState.WAITS, waits
    return ReviewState.PASSED, []
