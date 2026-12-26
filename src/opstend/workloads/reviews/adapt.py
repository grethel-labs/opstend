"""Adapting the adapter in a review (docs/design-autonomous-updates.md, "Adapting the
adapter").

When the new version failed on the copy, Zorec drafts a new version of the application's
adapter by the builder's rules (`builder.draft.check`): the model gets the running
definition, what it read in the notes and what the trial said, all as data. The draft
keeps the adapter's id and origin, takes the version `<version>+zorec.<n>` and the exact
images under review, and may name no image beyond the adapter's and the offered ones.
Steps 3 and 4 then run again with it; at most `MOST` drafts.

A draft is kept as a document of its own (`KIND`, `<review>:<n>`), not as the waiting
version of `workloads.pending`, which is a person's. The policy approves it for this
application's update only when the review passed with it (`found_for`); after the takeover
it replaces the catalog's adapter only when that is one written in this cluster
(`after_takeover`). An adapter built into OpsTend stays as it is: the application runs the
draft as its own definition, and the source's next version wins again.
"""

from __future__ import annotations

import difflib
from typing import Any

from opstend.builder.draft import SYSTEM, Draft, check
from opstend.builder.service import REPLY_TOKENS, AdapterBuild, adapter_yaml, material_prompt
from opstend.core.store import Store
from opstend.i18n import said, tr
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.models import Workload
from opstend.workloads.registry import adapted, image_parts
from opstend.workloads.reviews.model import AdapterChange, ReviewState, UpdateReview
from opstend.workloads.reviews.prompts import NotesForm
from opstend.zorec.providers import Provider, ProviderError

__all__ = ["KIND", "MOST", "AdapterChange", "after_takeover", "draft", "found_for", "version_for"]

KIND = "update_review_adapter"
MOST = 3
BUDGET = 24_000
TASK = (
    "[task: adapter] The application's adapter no longer fits the new version of its "
    "software. Change only what the new version needs (settings, environment, ports, "
    "health checks, volumes, a service beside it). Keep the names of volumes, services "
    "and settings that exist. Use exactly the images named in the current adapter and the "
    "new version's images."
)


def version_for(base: str, n: int) -> str:
    return f"{adapted(base)[0]}+zorec.{n}"


def _repos(images: list[str]) -> set[str]:
    out = set()
    for image in images:
        registry, repository, _ = image_parts(image.split("@", 1)[0])
        out.add(f"{registry}/{repository}")
    return out


def _material(review: UpdateReview, current: Adapter, form: NotesForm | None, trial: str) -> str:
    named = []
    if form is not None:
        for name in NotesForm.model_fields:
            named += [f"{name}: {i.text} ({i.line})" for i in getattr(form, name)]
    images = "\n".join(f"{s}: {i.split('@', 1)[0]}" for s, i in sorted(review.images.items()))
    notes = "\n\n".join(
        part
        for part in (
            f"The new version's images:\n{images}",
            "What the release notes say:\n" + "\n".join(named) if named else "",
            f"What the trial of the new version on a copy said:\n{trial}" if trial else "",
        )
        if part
    )
    build = AdapterBuild(
        adapter_id=current.id,
        name=current.name,
        files={"current adapter.yaml": adapter_yaml(current)},
        notes=notes,
    )
    return material_prompt(build, BUDGET)


def diff(old: Adapter, new: Adapter) -> list[str]:
    """The changed lines of the adapter, for the report."""
    lines = difflib.unified_diff(
        adapter_yaml(old).splitlines(), adapter_yaml(new).splitlines(), lineterm="", n=0
    )
    return [
        line
        for line in lines
        if line[:1] in "+-" and not line.startswith(("+++", "---")) and "version:" not in line
    ][:40]


async def draft(
    provider: Provider,
    review: UpdateReview,
    w: Workload,
    current: Adapter,
    form: NotesForm | None,
    trial: str,
    n: int,
) -> Draft:
    """Draft number `n`. Its adapter is None when the model is down or the draft breaks a
    rule; `problems` say which."""
    try:
        reply = await provider.complete(
            f"{TASK}\n\n{SYSTEM}",
            [{"role": "user", "content": _material(review, current, form, trial)}],
            max_tokens=REPLY_TOKENS,
        )
    except ProviderError as exc:
        return Draft(
            problems=[tr("The language model is not available right now ({exc}).", exc=said(exc))]
        )
    allowed = _repos([*(s.image or "" for s in current.services), *review.images.values()])
    # The material checked for images is empty: an image named only in notes or logs
    # (text from outside) is never one a draft may use.
    found = check(reply.text, "", allowed, current.id, current.origin)
    if found.unknown_images:
        found.problems.append(
            tr("The draft names images that are neither the adapter's nor the new version's: {images}",
               images=", ".join(found.unknown_images))
        )  # fmt: skip
    if not found.usable or found.adapter is None:
        found.adapter = None
        return found
    adapter = found.adapter
    before = {s.name: s.image for s in current.services}
    for service in adapter.services:
        if service.name in review.images:
            service.image = review.images[service.name]
        elif before.get(service.name):
            service.image = before[service.name]
    found.adapter = adapter.model_copy(
        update={"version": version_for(current.version, n), "origin": current.origin,
                "status": AdapterStatus.DRAFT, "provides": current.provides}
    )  # fmt: skip
    return found


def found_for(store: Store, p: dict[str, Any]) -> Adapter | None:
    """The draft an update job names, approved by the policy for this update: only when
    the job's review passed with exactly this version of the adapter and these images."""
    rid = str(p.get("review") or "")
    doc = store.get("update_review", rid) if rid else None
    if doc is None:
        return None
    review = UpdateReview.model_validate(doc)
    change = review.adapter
    if (
        review.workload != p.get("workload")
        or review.state not in (ReviewState.PASSED, ReviewState.TAKEN_OVER)
        or change is None
        or change.version != p.get("adapter")
        or (p.get("images") is not None and dict(p.get("images") or {}) != review.images)
    ):
        return None
    kept = store.get(KIND, change.pending)
    if kept is None or kept.get("review") != rid:
        return None
    found = Adapter.model_validate(kept, extra="ignore")
    if found.version != change.version:
        return None
    return found.model_copy(update={"status": AdapterStatus.APPROVED})


def after_takeover(store: Store, review: UpdateReview) -> dict[str, Any] | None:
    """The catalog document to write after the takeover of an adapted version, or None:
    only an adapter written in this cluster (kept in the store, approved) is replaced,
    never one built into OpsTend."""
    from opstend.workloads import pending

    change = review.adapter
    kept = store.get(KIND, change.pending) if change is not None else None
    if change is None or kept is None:
        return None
    current = store.get("adapter", str(kept.get("id")))
    if current is None or current.get("status") != AdapterStatus.APPROVED:
        return None
    if not pending.higher(change.version, str(current.get("version") or "")):
        return None
    return {**{k: v for k, v in kept.items() if k != "review"}, "status": AdapterStatus.APPROVED}
