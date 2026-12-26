"""OpsTend proposes its own update, as one rollout across all nodes.

The newest release that has been published for the wait of the rules (a day by default) is
proposed, in the area `opstend` of the rules: a person approves it unless the fleet turned
that area to "do it". A newer one replaces a proposal that still waits for approval; an
approved, planned or running rollout is never replaced or doubled, whoever began it. A
release a person turned down, or whose rollout failed, is not proposed again; a newer one is.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from opstend.cluster import rollout
from opstend.core.jobs import TERMINAL, Job, JobState, Step, StepState
from opstend.core.models import Node, NodeState
from opstend.core.policy import Category
from opstend.i18n import tr, trn
from opstend.selfmanage.proposal import OWN_UPDATE_KEY, Proposal
from opstend.updates import releases, selfupdate

KEY = OWN_UPDATE_KEY
# A waiting proposal is replaced by a newer release at the earliest after this: releases
# come many a day, and each replacement voids the approval links of the one before.
HOLD = timedelta(hours=24)
ACTION = "opstend.self_update"
SKIP_META = "own_update_skip"  # the newest version a person declined or that failed
FROM_SELF = "system"


# -- shared with the button on Updates ---------------------------------------------------


def target(node: Node, voters: Iterable[str], current: str, available: str) -> rollout.Target:
    return rollout.Target(
        id=node.id,
        name=f"OpsTend {node.name}",
        kind=rollout.TargetKind.OPSTEND,
        site=node.site,
        voter=node.id in set(voters),
        current=current,
        available=available,
        reboot=False,
        criticality=0,
    )


def constraints(
    voters: list[str], weak: str | None, weak_host: str | None, leader: str | None
) -> rollout.Constraints:
    # The voter with half a vote, as an OpsTend target and as its machine.
    half = ({weak} | ({weak_host} if weak_host else set())) if weak else set()
    count = len(voters)
    return rollout.Constraints(voters_total=count if count > 1 else 3, half=half, last=leader)


def step(node_id: str, version: str, wave: int, name: str) -> Step:
    return Step(
        action=ACTION,
        params={"node": node_id, "version": version},
        title=tr("Wave {w_index_1}: {names_tid}", w_index_1=wave + 1, names_tid=name),
    )


# -- what to propose ---------------------------------------------------------------------


def _versions_of(job: Job) -> list[str]:
    return [str(s.params.get("version", "")) for s in job.steps if s.action == ACTION]


def _highest(a: str, b: str) -> str:
    if not a or not b:
        return a or b
    try:
        return a if selfupdate.newer(a, b) else b
    except ValueError:
        return a


def declined(jobs: Iterable[Job], note: str) -> str:
    """The note of what is not proposed again, brought up to date: a release turned down
    (the proposal) or whose rollout failed (anybody's). A later rollout of it or of a newer
    one that succeeded takes the note away."""
    for job in sorted(jobs, key=lambda j: j.updated_at):
        versions = _versions_of(job)
        if not versions or job.state not in TERMINAL:
            continue
        version = ""
        for v in versions:
            version = _highest(version, v)
        rejected = job.state == JobState.REJECTED and (job.idempotency_key or "").startswith(KEY)
        failed = job.state in (JobState.FAILED, JobState.ROLLED_BACK) and any(
            s.action == ACTION and s.state in (StepState.FAILED, StepState.ROLLED_BACK)
            for s in job.steps
        )
        if rejected or failed:
            note = _highest(note, version)
        elif job.state == JobState.SUCCEEDED and note and _highest(version, note) == version:
            note = ""
    return note


def _old(version: str, published: str, now: datetime, wait: float) -> bool:
    try:
        return datetime.fromisoformat(published) <= now - timedelta(days=wait)
    except (ValueError, TypeError):
        return False


def chosen(
    listed: list[list[str]], nodes: list[Node], now: datetime, wait: float, skip: str
) -> str:
    """The newest release old enough for the wait, newer than some node and than what is
    not proposed again; "" without one."""
    best = ""
    for version, published in listed:
        if _old(version, published, now, wait):
            best = _highest(best, version)
    if not best or (skip and _highest(best, skip) == skip):
        return ""
    return best if any(releases.behind(n.version, best) for n in nodes) else ""


def _ids(node_ids: Iterable[str]) -> str:
    return hashlib.sha256(" ".join(sorted(node_ids)).encode()).hexdigest()[:8]


def version_of(job: Job) -> str:
    return (job.idempotency_key or "").removeprefix(KEY).split(":")[0]


def _still_fits(
    job: Job, listed: list[list[str]], nodes: list[Node], now: datetime, wait: float, skip: str
) -> bool:
    """Whether the waiting proposal is younger than `HOLD` and still says what would be
    proposed apart from the version: the same nodes behind, the same wait, a release that
    may still be proposed."""
    parts = (job.idempotency_key or "").removeprefix(KEY).split(":")
    if len(parts) != 3 or now - job.created_at >= HOLD or parts[2] != f"{wait:g}":
        return False
    version = parts[0]
    old = any(v == version and _old(v, p, now, wait) for v, p in listed)
    behind = [n.id for n in nodes if releases.behind(n.version, version)]
    declined_ = bool(skip) and _highest(version, skip) == skip
    return old and not declined_ and _ids(behind) == parts[1]


def _keep(job: Job) -> Proposal:
    """The waiting proposal as it is: what it was made from cannot be read right now."""
    return Proposal(
        Category.OPSTEND,
        job.target,
        job.stored_text("title"),
        job.stored_text("reason"),
        list(job.steps),
        key=job.idempotency_key or "",
        budget="opstend-update",
    )


def propose(
    *,
    note: Mapping[str, Any],
    nodes: list[Node],
    jobs: list[Job],
    wait: float,
    skip: str,
    voters: list[str],
    weak: str | None,
    weak_host: str | None,
    leader: str | None,
    now: datetime,
) -> list[Proposal]:
    """One proposal at most. `note`: what the last look for releases found."""
    open_ = [j for j in jobs if j.state not in TERMINAL and _versions_of(j)]
    ours = [
        j
        for j in open_
        if (j.idempotency_key or "").startswith(KEY)
        and j.requested_by == FROM_SELF
        and j.state == JobState.AWAITING_APPROVAL
    ]
    if len(open_) > len(ours):
        return []  # one is approved, planned, running or prepared by a person
    listed = note.get("releases")
    if listed is None or note.get("error"):
        return [_keep(j) for j in ours[:1]]
    there = [n for n in nodes if n.state != NodeState.LEFT]
    if ours and _still_fits(ours[0], listed, there, now, wait, skip):
        return [_keep(ours[0])]
    version = chosen(listed, there, now, wait, skip)
    if not version:
        return []
    behind = [n for n in there if releases.behind(n.version, version)]
    targets = [target(n, voters, n.version, version) for n in behind]
    try:
        waves = rollout.plan(targets, constraints(voters, weak, weak_host, leader))
    except rollout.PlanError:
        return []  # the Updates page says why no rollout can be planned
    names = {t.id: t.name for t in targets}
    steps = [step(tid, version, w.index, names[tid]) for w in waves for tid in w.targets]
    reason = tr("A newer release of OpsTend is out.")
    if too_old := [n.name for n in behind if "self-update" not in n.features]:
        reason = tr(
            "{reason} OpsTend on {names} is too old to update itself: update it once with the "
            "installer first.",
            reason=reason,
            names=", ".join(too_old),
        )
    if away := [n.name for n in behind if n.state == NodeState.DOWN]:
        reason = tr(
            "{reason} {names} cannot be reached right now.", reason=reason, names=", ".join(away)
        )
    title = trn(
        "Update OpsTend to {version} on {count} node",
        "Update OpsTend to {version} on {count} nodes",
        by="count",
        version=version,
        count=len(steps),
    )
    return [
        Proposal(
            Category.OPSTEND,
            "fleet",
            title,
            reason,
            steps,
            key=f"{KEY}{version}:{_ids(names)}:{wait:g}",
            budget="opstend-update",
        )
    ]


# -- what Operations and Updates say -----------------------------------------------------


def status(note: Mapping[str, Any], nodes: list[Node], now: datetime) -> dict[str, Any] | None:
    """How far the fleet lags: the releases after its oldest node's and the days since the
    first of them. None before the first look. `unknown`: the releases could not be read, so
    nothing may call the fleet current."""
    from opstend.workloads import going_back  # late: it reaches back to the reconciler

    if not note.get("checked_at"):
        return None
    there = [n for n in nodes if n.state != NodeState.LEFT]
    since = releases.oldest(n.version for n in there)
    listed = note.get("releases") or []
    newer = [(v, p) for v, p in listed if releases.behind(since, v)]
    latest = str(note.get("latest") or "")
    behind = bool(newer) or releases.behind(since, latest)
    days: int | None = None
    if newer:
        first = min((p for _, p in newer if p), default="")
        if first:
            days = max(0, (now - datetime.fromisoformat(first)).days)
    return {
        "behind": behind,
        "releases": len(newer) or None,
        "days": days,
        "unknown": bool(note.get("error")) or note.get("releases") is None,
        # What a node lost when an update did not become healthy and it went back.
        "lost": [
            tr("{name}: {what}.", name=name, what=going_back.what(code))
            for name, code in sorted(
                {(a, b) for n in there for a, b in (n.update_result or {}).get("lost", [])}
            )
            if code in going_back.CODES
        ],
        "too_old": [
            n.name
            for n in there
            if "self-update" not in n.features and releases.behind(n.version, latest)
        ],
    }
