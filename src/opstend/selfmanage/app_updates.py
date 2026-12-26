"""When OpsTend updates applications on its own.

Fixes (a rebuilt image or a patch release) follow the automation rule for security
patches and wait for the maintenance window; newer versions follow the rule for
upgrades, which asks by default. Every update is first tried on a copy of the data.
Something that did not work is not tried again by itself; something that could not be
tried, because another node was away, is, a few times (`updates.TRIES`).

A security advisory of the application's own software (see workloads.upstream) makes an
offer stronger, never automatic beyond the rules above: an update that fixes one says
so and is a security update, which runs at once or waits for the maintenance window as
the setting for security updates says (selfmanage.security_timing; by default at once
when the flaw is known to be exploited); a newer or major version that fixes one, which
is otherwise only shown, is proposed for a person to approve.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from opstend import model_release
from opstend.core.jobs import Step
from opstend.core.models import Finding
from opstend.core.policy import Category
from opstend.i18n import joined, tr
from opstend.selfmanage import autonomous
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.models import Environment, UpdatePolicy, Workload, WorkloadState
from opstend.workloads.redefine import AdapterUpdate, covered, failed_key
from opstend.workloads.updates import (
    FIXES,
    AppUpdates,
    ImageUpdate,
    UpdateKind,
    reference,
)
from opstend.workloads.upstream import AppNotes, finding_id


def _list(images: dict[str, str]) -> str:
    return ", ".join(f"{s} {reference(i)[1]}" for s, i in sorted(images.items()))


def _in_operation(w: Workload | None) -> bool:
    return (
        w is not None
        and w.environment == Environment.PRODUCTION
        and w.state == WorkloadState.RUNNING
        and w.updates != UpdatePolicy.OFF
    )


def propose_adapter(
    w: Workload, offered: AdapterUpdate, steps: list[Step], news: AppUpdates | None,
    name: Callable[[str], str],
) -> list[Proposal]:  # fmt: skip
    """An adapter update. One that lets the application reach more than before (another
    host, a port, a device, a capability) always asks a person; one that changes only
    images within fix releases or the checks follows the rule for fixes; any other the
    rule for upgrades. One that did not work is not tried again by itself."""
    if offered.blocked or not steps:
        return []
    failure = (news.failed if news else {}).get(failed_key(offered.version))
    if failure is not None:
        return [
            Proposal(
                Category.UPGRADE,
                f"workload/{w.id}",
                tr("The update of {name} did not work", name=name(w.id)),
                failure.reason,
                [],
                key=f"adapter-update-failed:{w.id}",
            )
        ]
    if news and (held := news.held(failed_key(offered.version))) is not None:
        return [autonomous.not_tried(f"workload/{w.id}", name(w.id), held)]
    ask = offered.asks or w.updates == UpdatePolicy.ASK
    category = Category.PATCH if offered.fixes_only and not ask else Category.UPGRADE
    lacking = model_release.held(offered.images.values())
    if lacking and not ask:
        return [
            autonomous.table_wait(
                w.id, name(w.id), model_release.newest(offered.images.values()) or "", lacking
            )
        ]
    key = hashlib.sha256(f"{w.id} {offered.version} {_list(offered.images)}".encode()).hexdigest()[
        :12
    ]
    return [
        Proposal(
            category,
            f"workload/{w.id}",
            tr("Update {name} to version {version} of its adapter", name=name(w.id),
               version=offered.version),
            # What changes is listed on the application's page under Versions.
            joined([tr("Adapter {before} → {after}", before=offered.current or "–",
                       after=offered.version), *([lacking] if lacking else [])], " · "),
            steps,
            key=f"adapter-update:{w.id}:{key}",
            budget=f"app-update:{w.id}",
            ask=ask,
        )
    ]  # fmt: skip


def _fixed(notes: AppNotes | None, items: list[ImageUpdate]) -> list[str]:
    """The advisories of the running version that these offered versions fix."""
    found: list[str] = []
    for i in items:
        offered = notes.notes_for(i.service, i.candidate) if notes else None
        found += [a for a in (offered.fixes if offered else []) if a not in found]
    return found


def _fixing(
    notes: AppNotes | None, advisories: list[str], findings: dict[str, Finding]
) -> list[Finding]:
    """The security findings of these advisories, as the scan ranked them (KEV, EPSS)."""
    if notes is None:
        return []
    target = f"workload/{notes.id}"
    return [
        f
        for s in notes.sources
        for a in s.advisories
        if a.id in advisories and (f := findings.get(finding_id(target, a, s.repository)))
    ]


def propose(
    workloads: list[dict[str, Any]],
    found: list[dict[str, Any]],
    name: Callable[[str], str],
    adapter_updates: list[dict[str, Any]] | None = None,
    notes: list[dict[str, Any]] | None = None,
    findings: list[Finding] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    reviews_ok: bool = False,
) -> list[Proposal]:
    """`reviews`: the stored update reviews; `reviews_ok`: every node can read them. Until
    then the rule `autonomous` works as `automatic`."""
    out: list[Proposal] = []
    apps = {w["id"]: Workload.model_validate(w) for w in workloads}
    reviewed = {
        w.id
        for w in apps.values()
        if reviews_ok and w.updates == UpdatePolicy.AUTONOMOUS and _in_operation(w)
    }
    notes_of = {doc.get("id"): AppNotes.model_validate(doc) for doc in notes or []}
    by_id = {f.id: f for f in findings or []}
    news_of = {doc.get("id"): AppUpdates.model_validate(doc) for doc in found}
    redefined: dict[str, dict[str, Any]] = {}
    for item in adapter_updates or []:
        w = apps.get(item["workload"])
        if w is None or not _in_operation(w):
            continue
        redefined[w.id] = item
        if w.id in reviewed:
            continue
        out += propose_adapter(w, item["offer"], item["steps"], news_of.get(w.id), name)
    for wid in sorted(reviewed):
        known_notes = notes_of.get(wid)

        def security(
            items: list[ImageUpdate], n: AppNotes | None = known_notes
        ) -> tuple[list[str], list[Finding]]:
            fixed = _fixed(n, items)
            return fixed, _fixing(n, fixed, by_id)

        out += autonomous.propose(
            apps[wid], news_of.get(wid), redefined.get(wid), reviews or [], name, security
        )
    for doc in found:
        news = AppUpdates.model_validate(doc)
        w = apps.get(news.id)
        if w is None or not _in_operation(w):
            continue
        current = {s.name: s.image for s in w.services}
        # Only what still applies to the version that runs now, and not what an adapter
        # update covers.
        pending = redefined.get(w.id)
        offered = covered(news.items, pending["offer"] if pending else None,
                          bool(pending and pending["curated"]))  # fmt: skip
        stale = [i for i in news.items if current.get(i.service) != i.current or i not in offered]
        due = [i for i in news.due() if i not in stale]
        known = notes_of.get(w.id)
        fixed = _fixed(known, due)
        lacking = model_release.held(i.candidate for i in due)
        if due and w.id not in reviewed and lacking and w.updates != UpdatePolicy.ASK:
            version = model_release.newest(i.candidate for i in due) or ""
            out.append(autonomous.table_wait(w.id, name(w.id), version, lacking))
        elif due and w.id not in reviewed:
            images = {i.service: i.candidate for i in due}
            only_fixes = all(i.kind in FIXES for i in due)
            category = Category.PATCH if only_fixes else Category.UPGRADE
            if w.updates == UpdatePolicy.ASK:
                category = Category.UPGRADE
            key = hashlib.sha256(f"{w.id} {_list(images)}".encode()).hexdigest()[:12]
            out.append(
                Proposal(
                    category,
                    f"workload/{w.id}",
                    tr("Update {name}", name=name(w.id)),
                    joined([
                        tr("Newer: {versions}. Fixes the security advisories {advisories}.",
                           versions=_list(images), advisories=", ".join(fixed))
                        if fixed
                        else tr("Newer: {versions}", versions=_list(images)),
                        *([lacking] if lacking else []),
                    ], " · "),
                    [Step(action="workload.update", params={"workload": w.id, "images": images})],
                    key=f"app-update:{w.id}:{key}",
                    budget=f"app-update:{w.id}",
                    ask=w.updates == UpdatePolicy.ASK,
                    # Whether it waits for the maintenance window: the setting for
                    # security updates decides.
                    security=bool(fixed),
                    fixes=_fixing(known, fixed, by_id),
                )
            )  # fmt: skip
        # A version only a person chooses (a major one, or newer than the adapter lets in)
        # is proposed for approval when it fixes an advisory nothing else fixes.
        beyond = [
            i
            for i in news.items
            if i.kind == UpdateKind.MAJOR
            and i not in stale
            and f"{i.service} {i.candidate}" not in news.failed
        ]
        if w.id in reviewed and w.update_options.majors:
            beyond = []  # reviewed and taken over like any other version
        for i in beyond:
            more = [a for a in _fixed(known, [i]) if a not in fixed]
            if not more:
                continue
            fixed += more
            version = reference(i.candidate)[1]
            key = hashlib.sha256(f"{w.id} {i.service} {i.candidate}".encode()).hexdigest()[:12]
            out.append(
                Proposal(
                    Category.UPGRADE,
                    f"workload/{w.id}",
                    tr("Update {name} to {version}: it fixes security advisories",
                       name=name(w.id), version=version),
                    tr("The running version is affected by {advisories}; {version} fixes them. "
                       "A newer version may change how data is stored: read its release "
                       "notes under Versions first.",
                       advisories=", ".join(more), version=version),
                    [Step(action="workload.update",
                          params={"workload": w.id, "images": {i.service: i.candidate}})],
                    key=f"app-update-advisory:{w.id}:{key}",
                    budget=f"app-update:{w.id}",
                    ask=True,  # never installed by itself
                    security=True,
                    fixes=_fixing(known, more, by_id),
                )
            )  # fmt: skip
        # A major version is only ever tried by a person, who saw that it did not work.
        failed = [
            i
            for i in news.items
            if f"{i.service} {i.candidate}" in news.failed
            and i.kind != UpdateKind.MAJOR
            and i not in stale
        ]
        if failed and w.id not in reviewed:
            first = failed[0]
            out.append(
                Proposal(
                    Category.UPGRADE,
                    f"workload/{w.id}",
                    tr("The update of {name} did not work", name=name(w.id)),
                    news.failed[f"{first.service} {first.candidate}"].reason,
                    [],
                    key=f"app-update-failed:{w.id}",
                )
            )
        waiting = [
            held
            for i in news.items
            if i.kind != UpdateKind.MAJOR
            and i not in stale
            and (held := news.held(f"{i.service} {i.candidate}")) is not None
        ]
        if waiting and w.id not in reviewed:
            out.append(autonomous.not_tried(f"workload/{w.id}", name(w.id), waiting[0]))
    return out
