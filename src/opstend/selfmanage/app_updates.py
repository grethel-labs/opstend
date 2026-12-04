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
from opstend.workloads.updates import FIXES, AppUpdates, UpdateKind, reference


def _list(images: dict[str, str]) -> str:
    return ", ".join(f"{s} {reference(i)[1]}" for s, i in sorted(images.items()))


def propose(
    workloads: list[dict[str, Any]],
    found: list[dict[str, Any]],
    name: Callable[[str], str],
) -> list[Proposal]:
    out: list[Proposal] = []
    apps = {w["id"]: Workload.model_validate(w) for w in workloads}
    for doc in found:
        news = AppUpdates.model_validate(doc)
        w = apps.get(news.id)
        if (
            w is None
            or w.environment != Environment.PRODUCTION
            or w.state != WorkloadState.RUNNING
            or w.updates == UpdatePolicy.OFF
        ):
            continue
        current = {s.name: s.image for s in w.services}
        # Only what still applies to the version that runs now.
        stale = [i for i in news.items if current.get(i.service) != i.current]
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
