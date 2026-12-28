"""Self-management of the update rule `autonomous` (docs/design-autonomous-updates.md).

An offered version is reviewed first (job `app.update.review`); the review runs on a copy
and changes nothing, but its backup stops the application for a moment, so it waits for
the maintenance window as the takeover does. A review that passed
is taken over by the update job of today, under the true category of the update (fixes,
newer versions): the policy approves it by its rule for reviewed jobs, and the kill switch,
the budgets and the window of that category apply. A review that waits or failed is shown
to a person. Nothing is reviewed or taken over twice."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from opstend import model_release
from opstend.core.jobs import Step
from opstend.core.models import Finding
from opstend.core.policy import Category
from opstend.i18n import tr, trn
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.models import UpdatePolicy, Workload
from opstend.workloads.redefine import AdapterUpdate, covered, failed_key, version_keys
from opstend.workloads.reviews.model import ReviewState, UpdateReview, needs_key, review_id
from opstend.workloads.updates import (
    FIXES,
    AppUpdates,
    ImageUpdate,
    Interruption,
    UpdateKind,
    reference,
)

ORDER = [UpdateKind.REBUILD, UpdateKind.PATCH, UpdateKind.MINOR, UpdateKind.MAJOR]


def _items(w: Workload, news: AppUpdates) -> list[ImageUpdate]:
    """What the rule reviews of the image offers: what is due, and new major versions
    with their switch; nothing built from source and nothing that did not work."""
    current = {s.name: s.image for s in w.services}
    items = [
        i
        for i in news.items
        if current.get(i.service) == i.current
        and i.commit is None
        and (i.kind != UpdateKind.MAJOR or w.update_options.majors)
    ]
    # One candidate per service: the newest kind offered.
    chosen: dict[str, ImageUpdate] = {}
    for i in items:
        if i.service not in chosen or ORDER.index(i.kind) > ORDER.index(chosen[i.service].kind):
            chosen[i.service] = i
    return list(chosen.values())


def _versions(images: dict[str, str]) -> str:
    return ", ".join(reference(i)[1] for _, i in sorted(images.items()))


def not_tried(target: str, name: str, held: Interruption) -> Proposal:
    """A version whose trials could not take place too often: a person looks at the nodes
    and starts it again. The version itself is not to blame."""
    return Proposal(
        Category.UPGRADE,
        target,
        tr("The update of {name} could not be tried", name=name),
        trn(
            "{reason} Nothing was changed, and this says nothing about the new version. "
            "OpsTend tried it {count} time and now waits for you: once both nodes are up, "
            "start the update again on the application's page under Versions.",
            "{reason} Nothing was changed, and this says nothing about the new version. "
            "OpsTend tried it {count} times and now waits for you: once both nodes are up, "
            "start the update again on the application's page under Versions.",
            reason=held.stored_text("reason"),
            count=held.count,
        ),
        [],
        key=f"app-update-interrupted:{target.removeprefix('workload/')}",
    )


def table_wait(workload_id: str, name: str, version: str, why: str) -> Proposal:
    """An engine update that waits for its model table: nothing is prepared (#655)."""
    return Proposal(
        Category.UPGRADE,
        f"workload/{workload_id}",
        tr("The update of {name} waits for its model table", name=name),
        why,
        [],
        key=f"model-table:{workload_id}:{version}",
    )


def propose(
    w: Workload,
    news: AppUpdates | None,
    redefined: dict[str, Any] | None,
    reviews: list[dict[str, Any]],
    name: Callable[[str], str],
    security: Callable[[list[ImageUpdate]], tuple[list[str], list[Finding]]] | None = None,
) -> list[Proposal]:
    """`security`: the advisories offered images fix, and their findings. Beside an
    adapter update, the image updates it does not cover are reviewed on their own, as the
    rule `automatic` offers them on their own."""
    offer: AdapterUpdate | None = redefined["offer"] if redefined else None
    if offer is not None and (offer.blocked or not redefined or not redefined["steps"]):
        offer = None
    if offer is None or news is None:
        return _propose(w, news, redefined, reviews, name, security)
    rest = covered(news.items, offer, bool(redefined and redefined.get("curated")))
    besides = news.model_copy(update={"items": rest})
    out = _propose(w, besides, None, reviews, name, security) if rest else []
    return _propose(w, news, redefined, reviews, name, security) + out


def _propose(
    w: Workload,
    news: AppUpdates | None,
    redefined: dict[str, Any] | None,
    reviews: list[dict[str, Any]],
    name: Callable[[str], str],
    security: Callable[[list[ImageUpdate]], tuple[list[str], list[Finding]]] | None,
) -> list[Proposal]:
    offer: AdapterUpdate | None = redefined["offer"] if redefined else None
    if offer is not None and (offer.blocked or not redefined or not redefined["steps"]):
        offer = None
    failed = news.failed if news else {}
    if offer is not None:
        images, adapter, kind = dict(offer.images), offer.version, "adapter"
        fixed: list[str] = []
        fixes: list[Finding] = []
        category = Category.PATCH if offer.fixes_only else Category.UPGRADE
        before = offer.current or ""
        after = offer.version
        takeover = [s.model_copy(deep=True) for s in redefined["steps"]]  # type: ignore[index]
        was_failed = failed.get(failed_key(offer.version))
    else:
        items = _items(w, news) if news else []
        if not items:
            return []
        images = {i.service: i.candidate for i in items}
        adapter = ""
        kind = str(max((i.kind for i in items), key=ORDER.index))
        category = Category.PATCH if all(i.kind in FIXES for i in items) else Category.UPGRADE
        before = _versions({i.service: i.current for i in items})
        after = _versions(images)
        takeover = [Step(action="workload.update", params={"workload": w.id, "images": images})]
        fixed, fixes = security(items) if security else ([], [])
        was_failed = next(
            (failed[k] for i in items if (k := f"{i.service} {i.candidate}") in failed), None
        )
    rid = review_id(w.id, images, adapter)
    doc = next((r for r in reviews if r.get("id") == rid), None)
    review = UpdateReview.model_validate(doc) if doc else None
    target = f"workload/{w.id}"
    if review is None:
        if was_failed is not None:
            return [
                Proposal(Category.UPGRADE, target, tr("The update of {name} did not work", name=name(w.id)),
                         was_failed.reason, [], key=f"app-update-failed:{w.id}")
            ]  # fmt: skip
        held = news.held(*version_keys(images, adapter)) if news else None
        if held is not None:
            return [not_tried(target, name(w.id), held)]
        params = {"workload": w.id, "review": rid, "kind": kind, "images": images,
                  "adapter": adapter, "from": before, "to": after,
                  "category": str(category)}  # fmt: skip
        return [
            Proposal(
                category,
                target,
                tr("Review the update of {name} to {version}", name=name(w.id), version=after),
                tr("On a copy of its data, without changing the application: function, "
                   "security, and what its release notes say."),
                [Step(action="app.update.review", params=params)],
                key=f"app-update-review-start:{rid}",
                budget=f"app-review:{w.id}",
                reviewed=True,
                # Its backup stops the application for a moment: the window applies, and
                # the setting for security updates decides, as for the takeover.
                security=bool(fixed),
                fixes=fixes,
            )
        ]  # fmt: skip
    if review.state == ReviewState.PASSED:
        if why := model_release.held(images.values()):
            return [table_wait(w.id, name(w.id), model_release.newest(images.values()) or "", why)]
        # An adapter update may keep the images: then its versions say what changes.
        versions = _versions(images) or f"{before} → {after}"
        for step in takeover:
            if step.action == "workload.update":
                step.params = {**step.params, "review": rid}
                if review.adapter is not None:
                    # The takeover is an adapter update to the version Zorec adapted.
                    step.params["adapter"] = review.adapter.version
                if (
                    review.tried
                    and w.updates == UpdatePolicy.AUTONOMOUS
                    and step.params.get("adapter")
                ):
                    # Built from source: exactly what the trial ran, or nothing.
                    step.params.update(tried=review.tried, basis=review.basis)
            elif step.action == "vulnerability_data.https" and review.adapter is None:
                # The managed vulnerability data service, reached without TLS so far. This
                # switch installs the catalog's version, so it cannot take over a draft.
                step.params = {**step.params, "review": rid, "adapter": adapter,
                               "images": images}  # fmt: skip
        return [
            Proposal(
                category,
                target,
                tr("Take over the reviewed update of {name} to {version}", name=name(w.id), version=after),
                tr("The review passed: {versions}. Fixes the security advisories {advisories}.",
                   versions=versions, advisories=", ".join(fixed))
                if fixed
                else tr("The review passed: {versions}.", versions=versions),
                takeover,
                key=f"app-update-review:{rid}",
                budget=f"app-update:{w.id}",
                reviewed=True,
                security=bool(fixed),
                fixes=fixes,
            )
        ]  # fmt: skip
    if review.state in (ReviewState.WAITS, ReviewState.FAILED, ReviewState.TAKEN_BACK):
        reasons = "; ".join(r.text for r in review.reasons) or tr("See the review.")
        title = {
            ReviewState.WAITS: tr(
                "The update of {name} to {version} waits for you", name=name(w.id), version=after
            ),
            ReviewState.FAILED: tr("The review of the update of {name} failed", name=name(w.id)),
            ReviewState.TAKEN_BACK: tr("The update of {name} did not work", name=name(w.id)),
        }[review.state]
        return [Proposal(Category.UPGRADE, target, title, reasons, [], key=needs_key(rid))]
    return []
