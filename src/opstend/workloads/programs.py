"""The applications page as a shop (docs/design-app-shop.md, "Interfaces").

Adapters that name the same program and come from the same place are one program; its
adapters are its variants. Installed applications are its instances, each with the state
of its update. The page renders one answer, `overview`, and holds no rule of its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.core.jobs import Job, JobState, StepState
from opstend.i18n import tr
from opstend.system_services import role_of
from opstend.workloads.catalog import Adapter, AdapterStatus, localized
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

UPDATE_ACTION = "workload.update"
# The most urgent first: with several open updates of one application, it is shown.
URGENCY = ("running", "failed", "taken_back", "waits", "reviewing", "scheduled", "available")
KINDS = ("rebuild", "patch", "minor", "major", "adapter")
SIGNATURES = ("failed", "unsigned", "not_checked", "verified")  # the worst first


# -- programs and their variants ---------------------------------------------------------


@dataclass
class Group:
    """One program: its id in the API, its variants (by `order`) and where it comes from."""

    id: str
    variants: list[Adapter]
    origin: str  # builtin | source | own
    repository: str | None = None
    problems: list[str] = field(default_factory=list)


def _repository(origin: str | None) -> str | None:
    if origin and origin.startswith("https://"):
        return origin.strip().rstrip("/").removesuffix(".git")
    return None


def place(adapter: Adapter, builtin: set[str]) -> tuple[str, str | None]:
    """(origin, repository): built in, from a source repository, or the fleet's own."""
    if adapter.id in builtin and adapter.status == AdapterStatus.CURATED:
        return "builtin", None
    repository = _repository(adapter.origin)
    return ("source", repository) if repository else ("own", None)


def _order(adapter: Adapter) -> tuple[int, str]:
    return (adapter.program.order if adapter.program else 100), adapter.id


def group(adapters: Iterable[Adapter], builtin: set[str]) -> list[Group]:
    """Programs of the catalog. Adapters join only when they come from the same place; one
    that names a program of another place stands alone as `<program>@<adapter>`."""
    by_place: dict[tuple[str, str, str | None], list[Adapter]] = {}
    for adapter in adapters:
        origin, repository = place(adapter, builtin)
        by_place.setdefault((adapter.program_id, origin, repository), []).append(adapter)
    out: list[Group] = []
    for program_id in sorted({key[0] for key in by_place}):
        places = [key for key in by_place if key[0] == program_id]

        # The place the program belongs to: built in, else the one with an adapter of
        # the program's own id, else the first.
        def rank(key: tuple[str, str, str | None], program_id: str = program_id) -> tuple:
            own_id = any(a.id == program_id for a in by_place[key])
            return (key[1] != "builtin", not own_id, key[1], key[2] or "")

        places.sort(key=rank)
        first, *others = places
        out.append(Group(program_id, sorted(by_place[first], key=_order), first[1], first[2]))
        for key in others:
            for adapter in sorted(by_place[key], key=_order):
                out.append(
                    Group(
                        f"{program_id}@{adapter.id}",
                        [adapter],
                        key[1],
                        key[2],
                        [
                            tr(
                                "This adapter names the program {program}, which comes "
                                "from another place. It is shown on its own.",
                                program=program_id,
                            )
                        ],
                    )
                )
    return out


def program_head(g: Group) -> dict[str, Any]:
    """Name and description of a program: those of its first variant."""
    first = g.variants[0]
    info = first.program
    return {
        "name": (info.name if info and info.name else None) or first.name,
        "description": (info.description if info and info.description else None)
        or first.description,
    }


def variant(adapter: Adapter) -> dict[str, Any]:
    info = adapter.program
    devices = sorted({str(d.kind) for d in adapter.devices})
    return {
        "adapter": adapter.id,
        "label": info.variant if info else adapter.name,
        "summary": info.summary if info else "",
        "order": info.order if info else 100,
        "part": bool(info and info.part),
        "version": adapter.version,
        "status": str(adapter.status),
        "devices": devices,
        "provides": [str(slot) for slot in adapter.provides],
        "egress": str(adapter.network.egress),
        "resources": {
            "cpus": adapter.resources.cpus,
            "memory_mb": adapter.resources.memory_mb,
            "storage_gb": adapter.resources.storage_gb,
        },
    }


def recommended(g: Group, fits: dict[str, list[str]]) -> str | None:
    """The first variant, by `order`, that fits a host and is no part."""
    for adapter in g.variants:
        if not (adapter.program and adapter.program.part) and fits.get(adapter.id):
            return adapter.id
    return None


# -- the state of an update --------------------------------------------------------------


def _updates(w: Workload, jobs: Iterable[Job]) -> list[Job]:
    """Jobs that update this application, newest first."""
    found = [
        j
        for j in jobs
        if any(s.action == UPDATE_ACTION and s.params.get("workload") == w.id for s in j.steps)
    ]
    return sorted(found, key=lambda j: j.created_at, reverse=True)


def _version_of(job: Job) -> str | None:
    for step in job.steps:
        if step.action != UPDATE_ACTION:
            continue
        if step.params.get("adapter"):
            return str(step.params["adapter"])
        for image in (step.params.get("images") or {}).values():
            from opstend.workloads.updates import reference

            try:
                return reference(str(image))[1] or None
            except ValueError:
                return None
    return None


def _text(state: str, version: str, step: int | None, steps: int | None) -> str:
    texts = {
        "available": tr("Version {version} is available.", version=version),
        "reviewing": tr("Version {version} is being reviewed.", version=version),
        "scheduled": tr("The update to {version} is scheduled.", version=version),
        "waits": tr("The update to {version} waits for approval.", version=version),
        "failed": tr("The update to {version} failed.", version=version),
        "taken_back": tr("The update to {version} was taken back.", version=version),
    }
    if state == "running":
        if step and steps:
            return tr(
                "Updating to {version}: step {step} of {steps}.",
                version=version,
                step=step,
                steps=steps,
            )
        return tr("Updating to {version}.", version=version)
    return texts[state]


def _update(
    state: str,
    version: str,
    kind: str,
    *,
    job: Job | None = None,
    step: int | None = None,
    steps: int | None = None,
    scheduled_for: datetime | str | None = None,
    review: str | None = None,
    reasons: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    when = scheduled_for.isoformat() if isinstance(scheduled_for, datetime) else scheduled_for
    return {
        "state": state,
        "version": version,
        "kind": kind if kind in KINDS else "minor",
        "text": _text(state, version, step, steps),
        "step": step,
        "steps": steps,
        "scheduled_for": when,
        "job": job.id if job else None,
        "review": review,
        "reasons": reasons or [],
    }


def _failed_because(job: Job) -> list[dict[str, str]]:
    """Why an update job failed: the error of the step that failed, else the job's
    message; one reason without a kind."""
    said = next((s.error for s in job.steps if s.error), None) or job.message
    return texts([{"text": said}]) if said else []


def _from_review(review: dict[str, Any], version: str, kind: str) -> dict[str, Any] | None:
    """A review's state in the contract's form (step and steps as numbers)."""
    state = review.get("state")
    if state not in URGENCY:
        return None
    step, steps = review.get("step"), review.get("steps")
    if isinstance(steps, list):
        running = [s for s in steps if isinstance(s, dict) and s.get("state") == "running"]
        step = int(running[0].get("n") or 0) or None if running else None
        steps = len(steps)
    return {
        **_update(
            state,
            str(review.get("version") or version),
            str(review.get("kind") or kind),
            step=step if isinstance(step, int) else None,
            steps=steps if isinstance(steps, int) else None,
            scheduled_for=review.get("scheduled_for"),
            review=review.get("review"),
            reasons=list(review.get("reasons") or []),
        ),
        "job": review.get("job"),
    }


def update_of(
    w: Workload,
    offer: dict[str, str] | None,
    jobs: Iterable[Job],
    review: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The state of one application's update, or None when it runs the newest version
    it may get. `offer` is {version, kind} of what is offered; `review` the state an
    update review gives (docs/design-autonomous-updates.md), which comes first."""
    version = offer["version"] if offer else ""
    kind = offer["kind"] if offer else "minor"
    found: list[dict[str, Any]] = []
    if review:
        shown = _from_review(review, version, kind)
        if shown is not None:
            return shown
    updating = _updates(w, jobs)
    for job in updating:
        said = _version_of(job) or version
        if job.state in (JobState.RUNNING, JobState.VERIFYING):
            done = sum(1 for s in job.steps if s.state in (StepState.DONE, StepState.SKIPPED))
            total = len(job.steps)
            found.append(
                _update("running", said, kind, job=job, step=min(done + 1, total), steps=total)
            )
        elif job.state == JobState.AWAITING_APPROVAL:
            found.append(_update("waits", said, kind, job=job))
        elif job.state == JobState.SCHEDULED:
            found.append(_update("scheduled", said, kind, job=job, scheduled_for=job.not_before))
    last = next((j for j in updating if j.state not in (JobState.PREVIEWED,)), None)
    if offer and last is not None and last.state in (JobState.FAILED, JobState.ROLLED_BACK):
        state = "failed" if last.state == JobState.FAILED else "taken_back"
        found.append(
            _update(
                state,
                _version_of(last) or version,
                kind,
                job=last,
                reasons=_failed_because(last) if state == "failed" else [],
            )
        )
    if offer:
        found.append(_update("available", version, kind))
    if not found:
        return None
    return min(found, key=lambda u: URGENCY.index(u["state"]))


def job_of(w: Workload, jobs: Iterable[Job]) -> dict[str, Any] | None:
    """`Instance.job`: the newest job of the instance that has not ended; else, while the
    instance does not run, the newest that ended without success (rejected, failed, taken
    back, cancelled). A job that succeeded is no news: the instance's state says it. None
    when there is neither. `jobs` newest first, as `Engine.list` gives them."""
    from opstend.core.jobs import TERMINAL

    mine = [j for j in jobs if j.target == f"workload/{w.id}" and j.state != JobState.PREVIEWED]
    shown = next((j for j in mine if j.state not in TERMINAL), None)
    if shown is None and w.state != WorkloadState.RUNNING:
        shown = next((j for j in mine if j.state in TERMINAL), None)
        if shown is not None and shown.state == JobState.SUCCEEDED:
            shown = None
    if shown is None:
        return None
    title = i18n.localize(shown.model_dump(mode="json")).get("title", shown.title)
    return {"id": shown.id, "state": str(shown.state), "title": str(title)}


def instance(
    w: Workload,
    adapters: dict[str, Adapter],
    host_names: dict[str, str],
    update: dict[str, Any] | None,
    job: dict[str, Any] | None = None,
) -> dict[str, Any]:
    tests = w.tests or []
    return {
        "workload": w.id,
        "name": w.name,
        "variant": w.adapter if w.adapter in adapters else None,
        "version": w.adapter_version or "",
        "host_name": host_names.get(w.host_id or ""),
        "environment": str(w.environment),
        "state": str(w.state),
        "role": role_of(adapters, w),
        "expires_at": w.expires_at.isoformat() if w.expires_at else None,
        "checks_passed": all(t.get("ok") for t in tests) if tests else None,
        "policy": str(w.updates),
        "update": update,
        "job": job,
    }


# -- the answer ---------------------------------------------------------------------------


def offer_of(rt: Runtime, w: Workload) -> dict[str, str] | None:
    """What is offered to an application in operation: a newer adapter, else the most
    far-reaching newer image (as `GET /api/workloads/{id}/updates` shows them)."""
    if w.environment != Environment.PRODUCTION or w.state == WorkloadState.REMOVED:
        return None
    from opstend.workloads.updates import AppUpdates, reference

    offered = rt.adapter_update(w)[0]
    if offered is not None:
        return {"version": offered.version, "kind": "adapter"}
    doc = rt.store.get("app_update", w.id)
    if not doc:
        return None
    news = AppUpdates.model_validate(doc)
    current = {s.name: s.image for s in w.services}
    items = [
        i
        for i in news.items
        if current.get(i.service) == i.current and f"{i.service} {i.candidate}" not in news.failed
    ]
    if not items:
        return None
    best = max(items, key=lambda i: KINDS.index(str(i.kind)))
    try:
        tag = reference(best.candidate)[1]
    except ValueError:
        tag = ""
    return {"version": best.version or tag or best.candidate[-12:], "kind": str(best.kind)}


# Review states whose reasons the page shows under the update's title.
EXPLAINED = ("waits", "taken_back", "failed")


def review_of(rt: Runtime, workload_id: str) -> dict[str, Any] | None:
    """The state of the newest update review (`opstend.workloads.reviews`), with its
    reasons while it waits (also held), was taken back or failed."""
    from opstend.workloads.reviews import store as reviews

    said = reviews.update_state(rt.store, workload_id)
    if said is None or said.get("state") not in EXPLAINED:
        return said
    newest = reviews.get(rt.store, str(said.get("review")))
    shown = [
        {"text": t["text"], "kind": str(r.kind)}
        for r, t in zip(newest.reasons, texts(newest.reasons), strict=True)
    ] if newest else []  # fmt: skip
    return {**said, "reasons": shown}


def update_default(rt: Runtime) -> str:
    """The update rule a new installation starts with (`GET /api/apps/update-default`)."""
    from opstend.workloads.reviews import settings

    return str(settings.default(rt.store)[0])


def _publisher(g: Group) -> str | None:
    if g.origin == "builtin":
        return "OpsTend"
    if g.repository:
        from opstend.builder.published import github_path

        path = github_path(g.repository)
        return path.split("/")[0] if path else g.repository
    return None


def texts(notes: Iterable[Any]) -> list[dict[str, str]]:
    """Stored notes (`text`, kept as `tr` made it) in the reader's language."""
    out = []
    for note in notes:
        data = note.model_dump(mode="json") if hasattr(note, "model_dump") else dict(note)
        out.append({"text": str(i18n.localize(data).get("text", ""))})
    return out


def follow_waiting(report: Any, adapter: Adapter) -> dict[str, Any] | None:
    """The newest release of a followed entry that waits for an administrator
    (`opstend.builder.follow` notes it as `Found.follow` in the kept look); `key`
    approves it."""
    from opstend.workloads import pending

    waits = [
        item
        for item in (report.found if report else [])
        if item.follow is not None
        and item.follow.state == "waits"
        and item.follow.adapter == adapter.id
        and pending.higher(item.version, adapter.version)
    ]
    if not waits:
        return None
    newest = waits[0]
    for item in waits[1:]:
        if pending.higher(item.version, newest.version):
            newest = item
    return {
        "adapter": adapter.id,
        "version": newest.version,
        "status": "waits",
        "key": newest.key,
        "reasons": texts(newest.follow.reasons if newest.follow else []),
    }


# Which waiting version the tile names first: an administrator's decision, then one
# ready to approve, then one that waits for its sandbox, then one nobody took yet.
WAITING = ("waits", "tested", "draft", "found")


def waiting_of(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """`Program.waiting`: the most urgent waiting version, with every one under `items`."""
    if not items:
        return None
    first = min(items, key=lambda i: WAITING.index(i["status"]) if i["status"] in WAITING else 99)
    return {
        "version": first["version"],
        "status": first["status"],
        "reasons": first["reasons"],
        "items": items,
    }


def waiting_items(rt: Runtime, g: Group) -> list[dict[str, Any]]:
    """A waiting version of each variant: one beside an approved adapter (`pending`), else
    a followed entry's newer release that waits for an administrator (`follow`). A
    pending version that is such a release keeps its key."""
    from opstend.builder import published
    from opstend.workloads import pending

    report = published.kept(rt.store)
    out: list[dict[str, Any]] = []
    for adapter in g.variants:
        followed = follow_waiting(report, adapter)
        if summary := pending.summary(rt.store, adapter.id):
            same = followed is not None and followed["version"] == summary["version"]
            out.append({"adapter": adapter.id, "version": summary["version"],
                        "status": summary["status"],
                        "key": followed["key"] if same and followed else None,
                        "reasons": []})  # fmt: skip
        elif followed:
            out.append(followed)
    return out


def _found(item: Any) -> dict[str, Any]:
    marks = [i.signature for i in item.images] or ["not_checked"]
    worst = min(marks, key=lambda s: SIGNATURES.index(s) if s in SIGNATURES else 0)
    return {
        "key": item.key,
        "release": item.release,
        "file_url": item.file_url,
        "signature": worst,
        "problems": texts(item.problems),
    }


def _program(rt: Runtime, g: Group, instances: list[dict[str, Any]]) -> dict[str, Any]:
    first = g.variants[0]
    head = program_head(g)
    waiting = waiting_of(waiting_items(rt, g))
    status = str(first.status)
    mark = None
    if not instances and status in (AdapterStatus.DRAFT, AdapterStatus.TESTED):
        mark = status
    return {
        "id": g.id,
        "name": head["name"],
        "description": head["description"],
        "category": first.category,
        "publisher": _publisher(g),
        "origin": g.origin,
        "repository": g.repository,
        "version": first.version,
        "status": status,
        "mark": mark,
        "system": any(a.provides for a in g.variants),
        "variants": [variant(a) for a in g.variants],
        "instances": instances,
        "waiting": waiting,
        "problems": [{"text": t} for t in g.problems],
        "found": None,
    }


def _texts_onto(model: Any, data: Any) -> None:
    """Put the translated texts of `data` (a dump of `model`, localized) onto `model`.
    Not validated again: the limits of the adapter format bind what an author writes, not
    a translation, which may be longer."""
    from pydantic import BaseModel

    for name in type(model).model_fields:
        mine, theirs = getattr(model, name), data.get(name) if isinstance(data, dict) else None
        if isinstance(mine, str) and isinstance(theirs, str) and mine != theirs:
            object.__setattr__(model, name, theirs)
        elif isinstance(mine, BaseModel) and isinstance(theirs, dict):
            _texts_onto(mine, theirs)
        elif isinstance(mine, list) and isinstance(theirs, list):
            for one, other in zip(mine, theirs, strict=False):
                if isinstance(one, BaseModel) and isinstance(other, dict):
                    _texts_onto(one, other)


def _localized(adapters: dict[str, Adapter], builtin: set[str]) -> dict[str, Adapter]:
    """Catalog adapters with their texts in the reader's language."""
    out = {}
    for key, adapter in adapters.items():
        if key in builtin and adapter.status == AdapterStatus.CURATED:
            shown = adapter.model_copy(deep=True)
            _texts_onto(shown, localized(adapter.model_dump(mode="json")))
            out[key] = shown
        else:
            out[key] = adapter
    return out


def build(rt: Runtime) -> list[dict[str, Any]]:
    """Every program with its variants, instances and update states."""
    from opstend.builder import published
    from opstend.workloads import pending

    builtin = set(rt.catalog)
    adapters = _localized(rt.adapters(), builtin)
    groups = group(adapters.values(), builtin)
    by_adapter = {a.id: g.id for g in groups for a in g.variants}
    host_names = {h.id: h.name for h in rt.fleet().hosts()}
    jobs = rt.engine.list()
    by_target: dict[str, list[Job]] = {}
    for j in jobs:
        by_target.setdefault(j.target, []).append(j)
    instances: dict[str, list[dict[str, Any]]] = {}
    orphans: dict[str, list[tuple[Workload, dict[str, Any]]]] = {}
    for doc in rt.store.list("workload"):
        w = Workload.model_validate(doc)
        if w.state == WorkloadState.REMOVED:
            continue
        update = update_of(w, offer_of(rt, w), jobs, review_of(rt, w.id))
        if update and update["state"] == "scheduled" and not update["scheduled_for"]:
            # Approved, and waiting for the maintenance window.
            update["scheduled_for"] = rt.policy.window.next_open()[0].isoformat()
        shown = instance(
            w, adapters, host_names, update, job_of(w, by_target.get(f"workload/{w.id}", []))
        )
        if w.adapter in by_adapter:
            instances.setdefault(by_adapter[w.adapter or ""], []).append(shown)
        else:
            orphans.setdefault(w.adapter or w.id, []).append((w, shown))
    out = [_program(rt, g, instances.get(g.id, [])) for g in groups]
    # Applications whose adapter is no longer in the catalog: a program of their own.
    for key, kept in sorted(orphans.items(), key=lambda item: item[0]):
        w = kept[0][0]
        definition = w.definition or {}
        out.append(
            {
                "id": key if key not in by_adapter else f"{key}@{w.id}",
                "name": str(definition.get("name") or w.name),
                "description": str(definition.get("description") or ""),
                "category": str(definition.get("category") or "other"),
                "publisher": None,
                "origin": "own",
                "repository": _repository(definition.get("origin")),
                "version": w.adapter_version or "",
                "status": str(definition.get("status") or AdapterStatus.APPROVED),
                "mark": None,
                "system": role_of(adapters, w) == "system",
                "variants": [],
                "instances": [shown for _, shown in kept],
                "waiting": None,
                "problems": [{"text": tr("Its adapter is no longer in the catalog.")}],
                "found": None,
            }
        )
    # What the sources offer and nobody took yet.
    report = published.kept(rt.store)
    taken = set(adapters)
    ids = {p["id"] for p in out}
    by_id = {p["id"]: p for p in out}
    for item in report.found if report else []:
        wanted = published.taken_id(item, rt.catalog)
        # A newer release of what the catalog has already (built in, or taken before):
        # it waits on that program's tile, it is no program of its own.
        known = item.adapter if item.builtin_version else wanted
        if known in taken:
            tile = by_id.get(by_adapter.get(known, ""))
            items = (tile["waiting"] or {}).get("items", []) if tile else []
            if (
                tile is not None
                and not any(i["adapter"] == known for i in items)
                and pending.higher(item.version, adapters[known].version)
            ):
                found = {"adapter": known, "version": item.version, "status": "found",
                         "key": item.key, "reasons": texts(item.problems)}  # fmt: skip
                tile["waiting"] = waiting_of([*items, found])
            continue
        key = wanted if wanted not in ids else f"{wanted}@{item.source}"
        ids.add(key)
        path = published.github_path(item.repository)
        out.append(
            {
                "id": key,
                "name": item.name,
                "description": item.description,
                "category": item.category,
                "publisher": path.split("/")[0] if path else None,
                "origin": "source",
                "repository": item.repository,
                "version": item.version,
                "status": str(AdapterStatus.DRAFT),
                "mark": "new",
                "system": bool(item.provides),
                "variants": [],
                "instances": [],
                "waiting": None,
                "problems": [],
                "found": _found(item),
            }
        )
    return out


def overview(rt: Runtime) -> dict[str, Any]:
    from opstend.builder import published

    report = published.kept(rt.store)
    look = rt.published_look
    from opstend.builder import follow

    settings = follow.look_state(rt)
    return {
        "checked_at": report.checked_at.isoformat() if report and report.checked_at else None,
        "next_check_at": settings["next_check_at"],
        "looking": look is not None and not look.done(),
        "interval_hours": settings["interval_hours"],
        "sources": sum(1 for s in published.load(rt.store).sources if s.enabled),
        "problems": [
            {"text": f"{gap['subject']}: {gap['text']}" if gap.get("subject") else gap["text"]}
            for gap in (
                i18n.localize(g.model_dump(mode="json")) for g in (report.gaps if report else [])
            )
        ]
        + [{"text": i18n.localize(text)} for text in rt.unreadable_adapters()],
        "update_default": update_default(rt),
        "programs": build(rt),
    }
