"""When OpsTend updates applications on its own.

Fixes (a rebuilt image or a patch release) follow the automation rule for security
patches and wait for the maintenance window; newer versions follow the rule for
upgrades, which asks by default. Every update is first tried on a copy of the data.
Something that did not work is not tried again by itself.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from opstend.core.jobs import Step
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.models import Environment, UpdatePolicy, Workload, WorkloadState
from opstend.workloads.redefine import AdapterUpdate, covered, failed_key
from opstend.workloads.updates import FIXES, AppUpdates, UpdateKind, reference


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
    ask = offered.asks or w.updates == UpdatePolicy.ASK
    category = Category.PATCH if offered.fixes_only and not ask else Category.UPGRADE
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
            tr("Adapter {before} → {after}", before=offered.current or "–",
               after=offered.version),
            steps,
            key=f"adapter-update:{w.id}:{key}",
            budget=f"app-update:{w.id}",
            ask=ask,
        )
    ]  # fmt: skip


def propose(
    workloads: list[dict[str, Any]],
    found: list[dict[str, Any]],
    name: Callable[[str], str],
    adapter_updates: list[dict[str, Any]] | None = None,
) -> list[Proposal]:
    out: list[Proposal] = []
    apps = {w["id"]: Workload.model_validate(w) for w in workloads}
    news_of = {doc.get("id"): AppUpdates.model_validate(doc) for doc in found}
    redefined: dict[str, dict[str, Any]] = {}
    for item in adapter_updates or []:
        w = apps.get(item["workload"])
        if w is None or not _in_operation(w):
            continue
        redefined[w.id] = item
        out += propose_adapter(w, item["offer"], item["steps"], news_of.get(w.id), name)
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
        if due:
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
                    tr("Newer: {versions}", versions=_list(images)),
                    [Step(action="workload.update", params={"workload": w.id, "images": images})],
                    key=f"app-update:{w.id}:{key}",
                    budget=f"app-update:{w.id}",
                    ask=w.updates == UpdatePolicy.ASK,
                )
            )
        # A major version is only ever tried by a person, who saw that it did not work.
        failed = [
            i
            for i in news.items
            if f"{i.service} {i.candidate}" in news.failed
            and i.kind != UpdateKind.MAJOR
            and i not in stale
        ]
        if failed:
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
    return out
