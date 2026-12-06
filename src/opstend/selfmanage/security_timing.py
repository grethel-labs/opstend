"""When a security update runs: the setting for security updates, applied to proposals.

A proposal that installs security updates (of a host, or of an application that fixes a
security finding or advisory) carries `security` and the findings it fixes. The setting
decides whether it is urgent, which only means that it does not wait for the maintenance
window: the autonomy level, budgets, cooldowns and the kill switch apply as always, and
what a person must approve (a newer major version) still waits for a person.

* `at_once`: every security update is urgent.
* `exploited_at_once` (default): urgent when it fixes a known exploited flaw, or one at or
  above the optional threshold (severity, EPSS).
* `in_window`: never urgent, even for known exploited flaws; the reason says so plainly.

The reason of each proposal names the rule that made it run now or wait.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from opstend.core.models import Finding, Node, NodeState, Severity
from opstend.core.policy import SECURITY_UPDATES, SecurityTiming, SecurityUpdates, Verdict
from opstend.core.policy import stored as stored_policy
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal

RANK = {Severity.LOW: 0, Severity.MEDIUM: 1, Severity.HIGH: 2, Severity.CRITICAL: 3}


class Rule(StrEnum):
    EXPLOITED = "exploited"  # fixes a known exploited flaw
    SEVERITY = "severity"  # fixes a flaw at or above the severity threshold
    EPSS = "epss"  # fixes a flaw at or above the EPSS threshold
    ALL_AT_ONCE = "all_at_once"  # the setting installs every security update at once
    REST_IN_WINDOW = "rest_in_window"  # nothing that runs at once: the window
    ALL_IN_WINDOW = "all_in_window"  # the setting keeps every security update for the window
    EXPLOITED_WAITS = "exploited_waits"  # known exploited, and still waits (in_window)


@dataclass(frozen=True)
class Timing:
    urgent: bool
    rule: Rule
    finding: Finding | None = None  # the flaw the rule is about


def _first(found: Iterable[Finding]) -> Finding | None:
    """The most pressing finding: severity, then EPSS."""
    ranked = sorted(found, key=lambda f: (-RANK[Severity(f.severity)], -(f.epss or 0)))
    return ranked[0] if ranked else None


def judge(setting: SecurityUpdates, fixes: Iterable[Finding]) -> Timing:
    """Whether a security update that fixes `fixes` runs at once, and by which rule."""
    fixes = list(fixes)
    exploited = _first(f for f in fixes if f.kev)
    timing = SecurityTiming(setting.timing)
    if timing is SecurityTiming.IN_WINDOW:
        if exploited is not None:
            return Timing(False, Rule.EXPLOITED_WAITS, exploited)
        return Timing(False, Rule.ALL_IN_WINDOW)
    if exploited is not None:
        return Timing(True, Rule.EXPLOITED, exploited)
    if timing is SecurityTiming.AT_ONCE:
        return Timing(True, Rule.ALL_AT_ONCE, _first(fixes))
    if setting.min_severity is not None:
        least = RANK[Severity(setting.min_severity)]
        severe = _first(f for f in fixes if RANK[Severity(f.severity)] >= least)
        if severe is not None:
            return Timing(True, Rule.SEVERITY, severe)
    if setting.min_epss is not None:
        likely = _first(f for f in fixes if f.epss is not None and f.epss >= setting.min_epss)
        if likely is not None:
            return Timing(True, Rule.EPSS, likely)
    return Timing(False, Rule.REST_IN_WINDOW)


def apply(proposals: Iterable[Proposal], setting: SecurityUpdates) -> None:
    """Decide for every security update among `proposals` whether it is urgent."""
    for p in proposals:
        if p.security:
            p.timing = judge(setting, p.fixes)
            p.urgent = p.timing.urgent


def _name(f: Finding | None) -> str:
    return (f.cve or f.title) if f is not None else "?"


def urgency(t: Timing) -> str:
    """Why an urgent security update does not wait for the window, as a whole sentence;
    shown while it waits for something else (a person, the kill switch, a budget)."""
    f = t.finding
    if t.rule is Rule.EXPLOITED:
        return tr("Urgent: fixes {cve}, which is known to be exploited", cve=_name(f))
    if t.rule is Rule.SEVERITY and f is not None and f.severity == Severity.CRITICAL:
        return tr("Urgent: fixes a critical flaw, {cve} (your setting)", cve=_name(f))
    if t.rule is Rule.SEVERITY:
        return tr("Urgent: fixes a high-severity flaw, {cve} (your setting)", cve=_name(f))
    if t.rule is Rule.EPSS:
        return tr(
            "Urgent: fixes {cve}, which is likely to be exploited soon: EPSS {epss} (your setting)",
            cve=_name(f),
            epss=f"{(f.epss if f else 0) or 0:.2f}",
        )
    return tr("Urgent: your setting installs every security update at once")


def says(t: Timing, verdict: Verdict, start: datetime | None) -> str | None:
    """The rule behind running now or waiting for the window, as a whole sentence; None
    when the verdict has its own reason (approval, kill switch, budget) or the window is
    open anyway."""
    f = t.finding
    if verdict == Verdict.RUN and t.urgent:
        if t.rule is Rule.EXPLOITED:
            return tr("Runs now: fixes {cve} (known exploited)", cve=_name(f))
        if t.rule is Rule.SEVERITY and f is not None and f.severity == Severity.CRITICAL:
            return tr("Runs now: fixes a critical flaw, {cve} (your setting)", cve=_name(f))
        if t.rule is Rule.SEVERITY:
            return tr("Runs now: fixes a high-severity flaw, {cve} (your setting)", cve=_name(f))
        if t.rule is Rule.EPSS:
            return tr(
                "Runs now: fixes {cve}, which is likely to be exploited soon: EPSS {epss} "
                "(your setting)",
                cve=_name(f),
                epss=f"{(f.epss if f else 0) or 0:.2f}",
            )
        return tr("Runs now: your setting installs every security update at once")
    if verdict == Verdict.WAIT_WINDOW and start is not None:
        if t.rule is Rule.EXPLOITED_WAITS:
            return tr(
                "Fixes {cve}, which is known to be exploited, and still waits for the window "
                "on {start:%a %H:%M} (your setting: all in the window). Until then the flaw "
                "stays open",
                cve=_name(f),
                start=start,
            )
        if t.rule is Rule.ALL_IN_WINDOW:
            return tr(
                "Waits for the window on {start:%a %H:%M} (your setting: all in the window)",
                start=start,
            )
        return tr(
            "Waits for the window on {start:%a %H:%M} (your setting: known exploited at once, "
            "the rest in the window)",
            start=start,
        )
    return None


def reboot_waits(store: Any, job_id: str, now: datetime | None = None) -> str | None:
    """Why the reboot within a host update (the check after an update with a way back,
    see updates.host_update_ops) waits for the maintenance window; None when it may
    reboot now. It waits when the rules started the update at once outside the window
    and the setting is not "install at once". An update in the window, or one a person
    approved, reboots as it checks; leaving enough controllers is checked by the reboot
    itself (hostpower)."""
    job = store.get("job", job_id) or {}
    if not job.get("urgent") or job.get("approved_by") != "policy":
        return None
    policy = stored_policy(store.meta("policy"), store.meta(SECURITY_UPDATES))
    if SecurityTiming(policy.security_updates.timing) is SecurityTiming.AT_ONCE:
        return None
    now = now or datetime.now(UTC)
    if policy.window.is_open(now):
        return None
    return tr(
        "The update ran at once outside the maintenance window; the reboot it needs waits "
        "for the window on {start:%a %H:%M} (your setting)",
        start=policy.window.next_open(now)[0],
    )


def controllers_short(nodes: list[Node], host_id: str) -> tuple[int, int] | None:
    """(healthy controllers left, needed) when rebooting `host_id` now would leave too
    few controllers to decide; None when it would not. As `hostpower.check_quorum`, from
    what the reconciler observes."""
    voters = [n for n in nodes if n.voter]
    if len(voters) < 2 or not any(n.host_id == host_id for n in voters):
        return None
    left = sum(
        1 for n in voters if n.host_id != host_id and NodeState(n.state) == NodeState.HEALTHY
    )
    needed = len(voters) // 2 + 1
    return (left, needed) if left < needed else None
