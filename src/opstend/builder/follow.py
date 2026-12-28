"""Approved services follow their new releases.

A service a person approved once (taken from a source and approved after its sandbox), or
one OpsTend ships from a project's own repository (for example the services of
grethel-labs), should not wait for a person at every release. After each look in the
sources (`opstend.builder.published`), a found service that is a **newer version of such a
catalog entry** is judged here:

* It is a version of the entry when it has the same adapter id and comes from the same
  repository: the repository the approved adapter was taken from (`origin`), or the one a
  built-in adapter names as its homepage. Only a strictly higher version counts.
* It replaces the entry by itself (`followed`, status approved, same id) when it is safe:
  the source follows new versions (`CatalogSource.follow`, on by default), every image is
  pinned and its signed build record was verified as built by that same repository, and the
  new version may reach or do nothing the one in use may not
  (`opstend.workloads.redefine.widens`). The audit log records `adapter.follow`.
* Otherwise it `waits`: the version in use stays, and an administrator approves the newer
  one with one click (`approve`); the reasons are shown. Until then it can be taken as a
  version waiting beside the approved one, to be tried in a sandbox (`workloads.pending`).

Applications that run the entry then get the new version through the usual adapter update
(`opstend.workloads.redefine`): tried on a copy of their data first, switched, checked and
rolled back on failure, as their update policy says; one that would reach more still asks a
person. A version OpsTend later ships itself under the same id wins again once it is at
least as new (`Runtime.adapters`), and the stored one is then removed (`superseded`).

The audit log records `adapter.follow` (by OpsTend), `adapter.follow.approve` (by the
administrator) and `adapter.superseded`.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import yaml

from opstend.builder import draft
from opstend.builder.published import (
    REPORT,
    Earlier,
    Follow,
    Found,
    Note,
    Report,
    Sources,
    adapter_from,
    github_path,
    kept,
    look_settings,
    next_check,
)
from opstend.builder.service import KIND as BUILDS
from opstend.i18n import tr
from opstend.workloads import pending
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.redefine import widens
from opstend.workloads.registry import parse_version

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.follow")

# Replicated, one per adapter id: the repository a catalog entry was taken from a source
# (`take`) or followed from. Only such entries follow; an adapter a model drafted from a
# repository names it as `origin` too, but it is not that project's own adapter.
KIND = "adapter_source"


def taken_from(store: Any) -> dict[str, str]:
    """`owner/name` of the repository each taken or followed entry came from, by id."""
    out: dict[str, str] = {}
    for doc in store.list(KIND):
        path = github_path(str(doc.get("repository") or ""))
        if path is not None:
            out[str(doc.get("id"))] = path
    return out


async def remember(rt: Runtime, adapter_id: str, repository: str | None) -> None:
    """Note that the entry `adapter_id` is the project's own adapter from `repository`."""
    if github_path(repository) is not None:
        await rt.write(
            {
                "op": "put",
                "kind": KIND,
                "id": adapter_id,
                "data": {"id": adapter_id, "repository": repository},
            }
        )


def newer(version: str, than: str) -> bool:
    """Whether `version` is a strictly higher release than `than`. Both must be plain
    version numbers (no pre-release or other suffix); anything else is not newer."""
    mine, theirs = parse_version(version), parse_version(than)
    if mine is None or theirs is None or mine[1] or theirs[1]:
        return False
    return mine[0] > theirs[0]


def repository_of(adapter: Adapter, taken: Mapping[str, str]) -> str | None:
    """`owner/name` of the GitHub repository a catalog entry follows: for an approved
    entry the one it was taken from a source (its `origin`, as `taken` remembers it), for
    a built-in adapter the one its homepage names. None for everything else."""
    if adapter.status == AdapterStatus.APPROVED:
        origin = github_path(adapter.origin)
        return origin if origin is not None and taken.get(adapter.id) == origin else None
    if adapter.status == AdapterStatus.CURATED:
        return github_path(adapter.homepage)
    return None


def entry_of(item: Found, adapters: dict[str, Adapter], taken: Mapping[str, str]) -> Adapter | None:
    """The approved or built-in catalog entry the found service is a version of, or None."""
    entry = adapters.get(item.adapter)
    if entry is None or not item.repository:
        return None
    mine = github_path(item.repository)
    return entry if mine is not None and repository_of(entry, taken) == mine else None


def unsafe(item: Found, old: Adapter, new: Adapter, follows: bool) -> list[str]:
    """Why a newer version cannot replace the one in use by itself; empty when it can."""
    reasons: list[str] = []
    if not follows:
        reasons.append(
            tr(
                "Following new versions is switched off for the source {source}.",
                source=item.source,
            )
        )
    own = github_path(item.repository)
    for check in item.images:
        if check.signature != "verified":
            reasons.append(
                tr(
                    "{service}: the image has no verified signed build record.",
                    service=check.service,
                )
            )
        elif check.source != own:
            reasons.append(
                tr(
                    "{service}: the image was built by another repository ({source}).",
                    service=check.service,
                    source=check.source or "-",
                )
            )
    reasons += widens(old, new)
    return reasons


def known_problems(entry: Adapter | None, repository: str | None) -> set[str]:
    """What the rules for found adapters say about the version in use itself, in their
    words. A newer version that breaks only these rules in the same words is judged like
    any other by what it may reach more (`widens`): a built-in service may do what found
    ones may not (inference's gateway publishes a port to the internet)."""
    if entry is None:
        return set()
    text = yaml.safe_dump(entry.model_dump(mode="json", exclude={"notes"}), sort_keys=False)
    checked = draft.check(text, text, set(), entry.id, repository, by_person=True, published=True)
    return {str(p) for p in checked.problems}


def forgiven(item: Found, entry: Adapter) -> set[str] | None:
    """The problems of the found service that the version in use has already, when these
    are all its problems and every image's signature verified; None otherwise."""
    if not item.problems:
        return set()
    if not item.images or any(c.signature != "verified" for c in item.images):
        return None
    known = known_problems(entry, item.repository)
    return known if all(p.text in known for p in item.problems) else None


def forgiven_to_try(
    item: Found, text: str, adapters: dict[str, Adapter], taken: Mapping[str, str]
) -> set[str]:
    """What a person may try in a sandbox although the rules for found adapters refuse it:
    what the version in use has already (`known_problems`), with verified signatures, and
    only while the newer version reaches nothing more than that one."""
    entry = entry_of(item, adapters, taken) or _unnoted(item, adapters, taken)
    if entry is None or not newer(item.version, entry.version):
        return set()
    if not item.images or any(c.signature != "verified" for c in item.images):
        return set()
    known = known_problems(entry, item.repository)
    try:
        made = adapter_from(item, text, entry.id, known)
    except ValueError:
        return set()
    return set() if widens(entry, made) else known


def judge(
    item: Found,
    text: str | None,
    adapters: dict[str, Adapter],
    follows: bool,
    taken: Mapping[str, str],
) -> tuple[Follow | None, Adapter | None]:
    """How the found service relates to the catalog (`Found.follow`), and the adapter that
    replaces the entry by itself when that is safe."""
    entry = entry_of(item, adapters, taken)
    known = forgiven(item, entry) if entry is not None else None
    if entry is None or known is None:
        return None, None
    if item.version == entry.version:
        return Follow(state="current", adapter=entry.id, current=entry.version), None
    if not newer(item.version, entry.version) or text is None:
        return None, None
    try:
        made = adapter_from(item, text, entry.id, known)
    except ValueError as exc:
        return Follow(
            state="waits", adapter=entry.id, current=entry.version, reasons=[Note(text=str(exc))]
        ), None
    reasons = unsafe(item, entry, made, follows)
    if reasons:
        return Follow(
            state="waits",
            adapter=entry.id,
            current=entry.version,
            reasons=[Note(text=r) for r in reasons],
        ), None
    return Follow(state="followed", adapter=entry.id, current=entry.version, automatic=True), made


def stored(item: Found, made: Adapter) -> dict[str, Any]:
    """The document a followed version is kept as: approved, under the entry's id, with
    the repository it came from."""
    made.status = AdapterStatus.APPROVED
    made.origin = item.repository
    made.notes = [
        *made.notes,
        tr(
            "Version {version} replaced the one in use by itself: its images are signed by "
            "its repository and it may reach nothing more.",
            version=item.version,
        )
        if item.follow and item.follow.automatic
        else tr("Version {version} was approved by an administrator.", version=item.version),
    ]
    return made.model_dump(mode="json")


def detail(item: Found, before: str, by: str) -> dict[str, Any]:
    """What the audit log keeps of a followed version."""
    return {
        "from": before,
        "to": item.version,
        "by": by,
        "source": item.source,
        "repository": item.repository,
        "release": item.release,
        "file": item.file,
        "sha256": item.sha256,
        "images": {c.service: c.pinned for c in item.images},
        "signatures": {c.service: c.signature for c in item.images},
        "reasons": [n.text for n in item.follow.reasons] if item.follow else [],
    }


async def replace(rt: Runtime, adapter_id: str, doc: dict[str, Any]) -> None:
    """Store the followed version as the catalog's entry. A version that waited beside the
    approved one for a sandbox (`workloads.pending`) and is not higher waits no more."""
    await rt.write({"op": "put", "kind": "adapter", "id": adapter_id, "data": doc})
    await remember(rt, adapter_id, doc.get("origin"))
    waiting = rt.store.get(pending.KIND, adapter_id)
    if waiting is not None and not pending.higher(
        str(waiting.get("version", "")), str(doc["version"])
    ):
        await rt.write({"op": "delete", "kind": pending.KIND, "id": adapter_id})


def is_followed_builtin(
    doc: dict[str, Any], builtin: Adapter | None, taken: Mapping[str, str]
) -> bool:
    """Whether a stored adapter is a followed version of the built-in one with its id."""
    return (
        builtin is not None
        and doc.get("status") == AdapterStatus.APPROVED
        and github_path(builtin.homepage) is not None
        and taken.get(str(doc.get("id"))) == github_path(builtin.homepage)
    )


def in_use(doc: dict[str, Any], builtin: Adapter | None, taken: Mapping[str, str]) -> bool:
    """Whether a stored adapter is used instead of the built-in one with its id: always,
    except a followed version that the built-in one has caught up with."""
    return not is_followed_builtin(doc, builtin, taken) or newer(
        str(doc.get("version", "")), builtin.version if builtin else ""
    )


async def superseded(rt: Runtime) -> None:
    """Remove followed versions of built-in adapters that OpsTend now ships at least as
    new: the built-in one is in use again."""
    taken = taken_from(rt.store)
    for doc in rt.store.list("adapter"):
        builtin = rt.catalog.get(doc.get("id", ""))
        if builtin is None or in_use(doc, builtin, taken):
            continue
        await rt.write({"op": "delete", "kind": "adapter", "id": doc["id"]})
        await rt.write({"op": "delete", "kind": KIND, "id": doc["id"]})
        rt.audit.record(
            "opstend",
            "adapter.superseded",
            f"adapter/{doc['id']}",
            detail={"stored": doc.get("version"), "builtin": builtin.version},
        )


def unrecognised(store: Any, adapters: Mapping[str, Adapter]) -> dict[str, str]:
    """Approved entries that name a GitHub repository as their origin but were never noted
    as its own adapter (taken before OpsTend noted it): id -> version in use."""
    taken = taken_from(store)
    return {
        a.id: a.version
        for a in adapters.values()
        if a.status == AdapterStatus.APPROVED
        and a.id not in taken
        and github_path(a.origin) is not None
    }


_LEFT_OUT = ("notes", "status", "origin", "architectures")


def _plain(adapter: Adapter) -> dict[str, Any]:
    out = {k: v for k, v in adapter.model_dump(mode="json").items() if k not in _LEFT_OUT}
    out["services"] = [{k: v for k, v in x.items() if k != "image"} for x in out["services"]]
    return out


def _digests(adapter: Adapter) -> dict[str, str | None]:
    return {x.name: (x.image or "").partition("@")[2] or None for x in adapter.services}


def differs(entry: Adapter, repository: str | None, text: str) -> str | None:
    """Why an approved entry is not the published adapter `text` of its repository at its
    own version; None when it is: the same definition, read with the rules for every
    adapter, and the same image digests."""
    checked = draft.check(text, text, set(), entry.id, repository, by_person=True, published=True)
    if checked.problems or checked.adapter is None:
        return tr("its published file does not pass the rules for adapters")
    published_digests = _digests(checked.adapter)
    if None in published_digests.values() or published_digests != _digests(entry):
        return tr("its images are not the ones the release names")
    if _plain(checked.adapter) != _plain(entry):
        return tr("it differs from the file the release publishes")
    return None


async def recognise(
    rt: Runtime, item: Found, entry: Adapter, earlier: Earlier | None, text: str | None
) -> str | None:
    """Note an approved entry without a note of its repository (`KIND`) as that
    repository's own adapter, when it is exactly the file its release `v<version>`
    published. Returns why not; None when it is noted now (audit `adapter.source`)."""
    if any(b.get("adapter_id") == entry.id for b in rt.store.list(BUILDS)):
        return tr("a model drafted an adapter with this id")
    if item.version == entry.version and text is not None:
        earlier = Earlier(
            version=item.version,
            release=str(item.release),
            file=item.file,
            sha256=item.sha256,
            text=text,
        )
    if earlier is None or earlier.version != entry.version:
        return tr("its release v{version} has no such file", version=entry.version)
    if (why := differs(entry, item.repository, earlier.text)) is not None:
        return why
    await remember(rt, entry.id, item.repository)
    rt.audit.record(
        "opstend",
        "adapter.source",
        f"adapter/{entry.id}",
        detail={
            "repository": item.repository,
            "release": earlier.release,
            "file": earlier.file,
            "sha256": earlier.sha256,
        },
    )
    return None


def _unnoted(
    item: Found, adapters: Mapping[str, Adapter], taken: Mapping[str, str]
) -> Adapter | None:
    """An approved entry with the found service's id and origin that is not noted yet."""
    entry = adapters.get(item.adapter)
    mine = github_path(item.repository)
    if (
        entry is None
        or mine is None
        or entry.status != AdapterStatus.APPROVED
        or entry.id in taken
        or github_path(entry.origin) != mine
    ):
        return None
    return entry


async def follow_all(rt: Runtime, report: Report, sources: Sources) -> None:
    """Judge every found service against the catalog, store the versions that follow by
    themselves, and note on each found service what happened (`Found.follow`)."""
    await superseded(rt)
    follows = {s.id: s.follow for s in sources.sources}
    done: set[str] = set()
    for item in report.found:
        entry = _unnoted(item, rt.adapters(), taken_from(rt.store))
        if entry is not None and not item.problems:
            why = await recognise(
                rt,
                item,
                entry,
                rt.published.earlier.get(item.key),
                rt.published.text(item.key),
            )
            if why is not None:
                item.follow = Follow(
                    state="waits",
                    adapter=entry.id,
                    current=entry.version,
                    reasons=[
                        Note(
                            text=tr(
                                "{version} in use cannot be recognised as this repository's own adapter: {why}. An administrator approves this version, or take it again.",
                                version=entry.version,
                                why=why,
                            )
                        )
                    ],
                )
                continue
        state, made = judge(
            item,
            rt.published.text(item.key),
            rt.adapters(),
            follows.get(item.source, False),
            taken_from(rt.store),
        )
        item.follow = state
        if state is not None and item.problems:
            # Forgiven (`forgiven`): the version in use has them already. Shown as notes,
            # so that the page does not call the service unusable.
            item.notes += [
                Note(
                    text=tr(
                        "{problem} – already so in the version in use.",
                        problem=p.stored_text("text"),
                    )
                )
                for p in item.problems
            ]
            item.problems = []
        if made is None or state is None or state.adapter in done:
            continue
        done.add(state.adapter)
        await replace(rt, state.adapter, stored(item, made))
        rt.audit.record(
            "opstend",
            "adapter.follow",
            f"adapter/{state.adapter}",
            detail=detail(item, state.current, "opstend"),
        )
        log.info("%s follows version %s", state.adapter, item.version)


def waiting(store: Any, adapter_id: str) -> dict[str, Any] | None:
    """The newer version of `adapter_id` that the last look found waiting for an
    administrator: `{version, status: "waits", key, reasons}`, or None. `key` is what
    `take` and `approve` are given; it stays the same while the same file waits. `reasons` are `Note`s,
    told in the reader's language when dumped like the found services."""
    report = kept(store)
    best: Found | None = None
    for item in report.found if report else []:
        if (
            item.follow is not None
            and item.follow.state == "waits"
            and item.follow.adapter == adapter_id
            and (best is None or newer(item.version, best.version))
        ):
            best = item
    if best is None or best.follow is None:
        return None
    return {
        "version": best.version,
        "status": "waits",
        "key": best.key,
        "reasons": list(best.follow.reasons),
    }


def look_state(rt: Runtime) -> dict[str, Any]:
    """When OpsTend looked in the sources, when it looks next by itself, and how often
    (`published.LOOK`), as the applications page shows it."""
    report = kept(rt.store)
    checked_at = report.checked_at if report else None
    hours = look_settings(rt.store).interval_hours
    upcoming = next_check(checked_at, hours)
    return {
        "checked_at": checked_at.isoformat() if checked_at else None,
        "next_check_at": upcoming.isoformat() if upcoming else None,
        "interval_hours": hours,
    }


async def approve(rt: Runtime, item: Found, text: str, user: str) -> str:
    """An administrator lets a newer version that waits replace the one in use."""
    if item.follow is None or item.follow.state != "waits":
        raise ValueError(tr("This version does not wait for approval."))
    adapters, taken = rt.adapters(), taken_from(rt.store)
    entry = entry_of(item, adapters, taken) or _unnoted(item, adapters, taken)
    if entry is None or entry.id != item.follow.adapter or not newer(item.version, entry.version):
        raise ValueError(tr("The catalog changed since the look. Look for new services again."))
    made = adapter_from(item, text, entry.id, known_problems(entry, item.repository))
    await replace(rt, entry.id, stored(item, made))
    rt.audit.record(
        user,
        "adapter.follow.approve",
        f"adapter/{entry.id}",
        detail=detail(item, entry.version, user),
    )
    item.follow = Follow(state="followed", adapter=entry.id, current=entry.version)
    report = kept(rt.store)
    if report is not None:
        for other in report.found:
            if other.key == item.key:
                other.follow = item.follow
        await rt.write({"op": "meta", "key": REPORT, "value": report.model_dump_json()})
    return entry.id


__all__ = [
    "KIND",
    "approve",
    "entry_of",
    "follow_all",
    "forgiven",
    "in_use",
    "is_followed_builtin",
    "judge",
    "known_problems",
    "look_state",
    "newer",
    "remember",
    "replace",
    "repository_of",
    "superseded",
    "taken_from",
    "unsafe",
    "waiting",
]
