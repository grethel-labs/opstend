"""The images an update offers, checked before anyone approves them (#231, #232).

When the look for newer versions has stored an offer, `start` checks each newly offered
registry digest in the background, on the application's host: the same scan of files and
configuration as for running images (`imagechecks`, reduced at the scan boundary). The
result is appended to the offer, and the preview of the update says it (`with_checks`).

A check never holds anything up: the offer is stored first, one that fails or is missing
is said as such, and the update can be approved either way. One digest is loaded and
checked once; what was loaded only for that is removed again.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from pydantic import Field

from opstend.core.jobs import JobState
from opstend.core.models import Localized, utcnow
from opstend.core.store import Store
from opstend.i18n import joined, tr
from opstend.security import imagechecks, images, isolated, scanner_trust

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.security")

KIND = "app_update"
SHOWN = 5  # findings of one image named in a preview
# How long OpsTend's own proposal waits for a check: what the scanner may take for one
# image, to download and to read it.
LIMIT_SECONDS = 1800 + isolated.SCAN_SECONDS


class ImageCheck(Localized):
    """What is inside one offered image: the reduced answer of the scan, never a value."""

    ref: str = ""  # registry/name@sha256:..., what was read
    arch: str = ""  # of the host it was read on: one digest holds an image per platform
    image_id: str = ""
    secrets: list[dict[str, str]] = Field(default_factory=list)
    config: list[dict[str, str]] = Field(default_factory=list)
    history: bool = True
    error: str = ""
    checked_at: datetime = Field(default_factory=utcnow)


def _by_digest(image: str) -> str:
    """`name@digest` of an offered image, without its tag; "" without a digest."""
    from opstend.workloads.updates import reference

    digest = image.partition("@")[2]
    return f"{reference(image)[0]}@{digest}" if digest.startswith("sha256:") else ""


def running_refs(w: dict[str, Any]) -> dict[str, str]:
    """Service -> the image of it that runs, as `name@digest` (a built one by its ID);
    services whose running bytes are not known are left out."""
    pins = w.get("pins") or {}
    out = {}
    for service in w.get("services") or []:
        name = service["name"]
        if built := service.get("image_id"):
            out[name] = images.built_ref(built)
        elif ref := _by_digest(str(pins.get(name) or service.get("image") or "")):
            out[name] = ref
    return out


def carried(previous: Any, refs: dict[str, str]) -> dict[str, ImageCheck]:
    """The checks of the running images kept from the last look: an image is read once,
    also one that was checked as an offer and has been installed since."""
    out = {s: c for s, c in previous.running.items() if s in refs}
    for service, ref in refs.items():
        if service in out and out[service].ref == ref:
            continue
        for check in previous.checks.values():
            if check.ref == ref and not check.error:
                out[service] = check
    return out


def _had(store: Store, workload_id: str, service: str) -> ImageCheck | None:
    """The check of what `service` runs now; None when there is none to compare with."""
    ref = running_refs(store.get("workload", workload_id) or {}).get(service)
    if not ref:
        return None
    found = _as_built(store, ref) or (
        (store.get(KIND, workload_id) or {}).get("running") or {}
    ).get(service)
    if not found or found.get("error") or found.get("ref") != ref:
        return None
    return ImageCheck.model_validate(found)


def wanted(doc: dict[str, Any]) -> dict[str, str]:
    """What an offer names in a registry: the key a result is kept under -> what is read.
    A release built from source is checked when it is built (`_as_built`)."""
    from opstend.workloads.updates import reference

    out = {
        str(i["candidate"]): ref
        for i in doc.get("items") or []
        if not i.get("commit") and (ref := _by_digest(str(i.get("candidate") or "")))
    }
    for image, digest in (doc.get("adapter_digests") or {}).items():
        ref = f"{reference(image)[0]}@{digest}"
        out[ref] = ref
    return out


# --- checking --------------------------------------------------------------------------

_running: weakref.WeakKeyDictionary[Any, set[str]] = weakref.WeakKeyDictionary()
_hosts: weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def start(rt: Runtime, workload_id: str) -> None:
    """Check what `workload_id` is now offered, in the background; never waits."""
    busy = _running.setdefault(rt, set())
    if rt.demo or workload_id in busy:
        return
    busy.add(workload_id)
    task = asyncio.create_task(check_offer(rt, workload_id))
    rt._tasks.append(task)  # held, and cancelled when OpsTend stops

    def done(task: asyncio.Task[None]) -> None:
        busy.discard(workload_id)
        if task in rt._tasks:
            rt._tasks.remove(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            log.warning("the offered images of %s were not checked: %s", workload_id, exc)

    task.add_done_callback(done)


async def check_offer(rt: Runtime, workload_id: str) -> None:
    w = rt.store.get("workload", workload_id) or {}
    host_id = str(w.get("host_id") or "")
    if host_id not in rt.machines:
        return
    tags = (rt.store.get("host", host_id) or {}).get("tags") or []
    arch = next((t.split("=", 1)[1] for t in tags if t.startswith("arch=")), "amd64")
    lock = _hosts.setdefault(rt, {}).setdefault(host_id, asyncio.Lock())
    tried: set[str] = set()

    def untried() -> dict[str, str]:
        doc = rt.store.get(KIND, workload_id) or {}
        return {k: v for k, v in wanted(doc).items() if k not in tried}

    async def read(ref: str) -> ImageCheck:
        return _elsewhere(rt.store, ref, arch) or await _check(
            rt, rt.machines[host_id].runner, ref, arch, workload_id
        )

    try:
        # What runs now first: an offer's findings are told against it.
        offered = wanted(rt.store.get(KIND, workload_id) or {})
        for service, ref in running_refs(w).items() if offered else ():
            if _as_built(rt.store, ref):
                continue
            async with lock:
                have = ((rt.store.get(KIND, workload_id) or {}).get("running") or {}).get(service)
                if have and have.get("ref") == ref and not have.get("error"):
                    continue
                found = await read(ref)
                if (doc := rt.store.get(KIND, workload_id)) is None:
                    return
                running = {**(doc.get("running") or {}), service: found.model_dump(mode="json")}
                data = {**doc, "running": running}
                await rt.write({"op": "put", "kind": KIND, "id": workload_id, "data": data})
        # A newer offer may be stored while this one is checked (`start` then leaves it
        # to this task): look again until there is nothing new.
        while todo := untried():
            key, ref = next(iter(todo.items()))
            tried.add(key)
            async with lock:  # one image at a time on one host
                have = ((rt.store.get(KIND, workload_id) or {}).get("checks") or {}).get(key)
                if have and not have.get("error") and have.get("arch") == arch:
                    continue
                found = await read(ref)
                doc = rt.store.get(KIND, workload_id)
                if doc is None or key not in wanted(doc):
                    continue  # no longer offered
                checks = {**(doc.get("checks") or {}), key: found.model_dump(mode="json")}
                await rt.write(
                    {
                        "op": "put",
                        "kind": KIND,
                        "id": workload_id,
                        "data": {**doc, "checks": checks},
                    }
                )
    finally:
        if not (task := asyncio.current_task()) or not task.cancelling():
            await _release(rt, workload_id)


async def _release(rt: Runtime, workload_id: str) -> None:
    """Nothing is awaited any more: what has no result by now was not checked."""
    doc = rt.store.get(KIND, workload_id)
    if doc and doc.get("checking_until"):
        data = {**doc, "checking_until": None}
        await rt.write({"op": "put", "kind": KIND, "id": workload_id, "data": data})


def awaiting(doc: dict[str, Any], found_at: datetime) -> datetime | None:
    """Until when the check of a freshly found offer is awaited; None: nothing to check."""
    if wanted(doc).keys() <= (doc.get("checks") or {}).keys():
        return None
    return found_at + timedelta(seconds=LIMIT_SECONDS)


def awaited(docs: list[dict[str, Any]], now: datetime) -> set[str]:
    """The applications whose offered images are still being checked."""
    return {
        str(d.get("id"))
        for d in docs
        if (until := d.get("checking_until")) and now < datetime.fromisoformat(until)
    }


def _elsewhere(store: Store, ref: str, arch: str) -> ImageCheck | None:
    """A finished check of the same digest, whichever application it was offered to."""
    for doc in store.list(KIND):
        for found in [*(doc.get("checks") or {}).values(), *(doc.get("running") or {}).values()]:
            if found.get("ref") == ref and found.get("arch") == arch and not found.get("error"):
                return ImageCheck.model_validate(found)
    return None


def _about_to_use(rt: Runtime, ref: str, workload_id: str) -> bool:
    """Whether a job under way may have loaded this image without a container of it yet:
    one of the application, or one that names the digest."""
    digest = ref.partition("@")[2]
    under_way = (JobState.SCHEDULED, JobState.RUNNING, JobState.VERIFYING)
    return any(
        job.state in under_way
        and (
            job.target == f"workload/{workload_id}"
            or any(digest in str(step.params) for step in job.steps)
        )
        for job in rt.engine.list(open_only=True)
    )


async def _check(rt: Runtime, runner: Any, ref: str, arch: str, workload_id: str) -> ImageCheck:
    from opstend.security import fleet

    # Only an approved, verified release of the scanner runs (see scanner_trust).
    status = await asyncio.to_thread(
        scanner_trust.assess, images.TRIVY, before=fleet.state(rt.store).get("scanner") or {}
    )
    if not status.usable:
        reason = tr("The scanner is not trusted: {reason}", reason=status.reason or status.state)
        return ImageCheck(ref=ref, arch=arch, error=reason)
    done = await isolated.scan_leaving_nothing(
        runner,
        images.TRIVY,
        ref,
        imagechecks.CHECKS,
        images._known,
        keep=lambda: _about_to_use(rt, ref, workload_id),
    )
    if done.report is None:
        return ImageCheck(ref=ref, arch=arch, error=done.reason)
    checks = imagechecks.from_report(done.report)
    imagechecks.remember(checks)
    return ImageCheck(
        ref=ref,
        arch=arch,
        image_id=checks.image_id,
        secrets=checks.secrets,
        config=checks.config,
        history=checks.history,
    )


# --- what the preview says -------------------------------------------------------------


def with_checks(store: Store, p: dict[str, Any], text: str) -> str:
    """The preview of an update, followed by what is known about its new images."""
    lines = described(store, p)
    if not lines:
        return text
    return tr("{update}. {checks}", update=text, checks=joined(lines, " "))


def described(store: Store, p: dict[str, Any]) -> list[str]:
    """One or more sentences per new image of an update's `images`."""
    doc = store.get(KIND, str(p.get("workload"))) or {}
    checks = doc.get("checks") or {}
    out: list[str] = []
    for service, image in sorted((p.get("images") or {}).items()):
        ref = _by_digest(str(image))
        if not ref:  # a release built from source has no image yet
            continue
        found = checks.get(image) or checks.get(ref) or _as_built(store, ref)
        if found is None:
            out.append(
                tr(
                    "The new image of {service} was not checked yet: what is inside it is "
                    "not known.",
                    service=service,
                )
            )
            continue
        had = _had(store, str(p.get("workload")), service)
        out += _sentences(service, ref.partition("@sha256:")[2][:12], found, had)
    return out


def installed_findings(store: Store, p: dict[str, Any]) -> list[dict[str, str]]:
    """What of the new images of an update is worth telling somebody who read no preview:
    every embedded secret, and the settings of weight that the deployment does not take
    back. Where and which kind, never a value."""
    doc = store.get(KIND, str(p.get("workload"))) or {}
    checks = doc.get("checks") or {}
    out: list[dict[str, str]] = []
    for service, image in sorted((p.get("images") or {}).items()):
        ref = _by_digest(str(image))
        found = (checks.get(image) or checks.get(ref) or _as_built(store, ref)) if ref else None
        if found is None:
            continue
        check = ImageCheck.model_validate(found)
        named = {"service": service, "digest": ref.partition("@sha256:")[2][:12]}
        had = _had(store, str(p.get("workload")), service)
        secrets, _, config, _ = imagechecks.since_running(check.secrets, check.config, had)
        out += [
            {
                **named,
                "kind": "secret",
                "title": s["title"],
                "rule": s["rule"],
                "where": s["location"],
                **({"keyless": s["keyless"]} if s.get("keyless") else {}),
            }
            for s in secrets
        ]
        out += [
            {**named, "kind": "setting", "title": c["title"], "rule": c["id"], "where": ""}
            for c in config
            if c["severity"] in ("HIGH", "CRITICAL") and imagechecks.deployment(c["id"]) is None
        ]
    return out


def _as_built(store: Store, ref: str) -> dict[str, Any] | None:
    """What the build checked in an image OpsTend built, in the shape of a check of a
    published one; None when nothing was checked."""
    from opstend.builder.image import BUILT, BuiltImage
    from opstend.builder.image import KIND as BUILT_KIND

    if not ref.startswith(BUILT):
        return None
    doc = store.get(BUILT_KIND, ref.partition("@sha256:")[2])
    if doc is None:
        return None
    built = BuiltImage.model_validate(doc)
    if built.secrets is None and not built.checks_error:
        return None
    return ImageCheck(
        ref=ref,
        image_id=built.image_id.removeprefix("sha256:"),
        secrets=built.secrets or [],
        config=built.config or [],
        # Without settings and without a failed check, the image had no build history.
        history=built.config is not None or bool(built.checks_error),
        error=built.stored_text("checks_error"),
    ).model_dump(mode="json")


def _sentences(service: str, digest: str, doc: dict[str, Any], had: ImageCheck | None) -> list[str]:
    check = ImageCheck.model_validate(doc)
    named = {"service": service, "digest": digest}
    if check.error:
        return [
            tr(
                "The new image of {service} (digest {digest}) was not checked: {reason}.",
                reason=check.stored_text("error"),
                **named,
            )
        ]
    secrets, known, config, known_config = imagechecks.since_running(
        check.secrets, check.config, had
    )
    out = []
    if secrets:
        out.append(
            tr(
                "Embedded secrets in the new image of {service} (digest {digest}, image ID "
                "{id}): {found}. Values are not shown or kept.",
                id=check.image_id[:12],
                found=_secrets(secrets),
                **named,
            )
        )
    elif not known:
        out.append(
            tr(
                "The new image of {service} (digest {digest}, image ID {id}) has no embedded "
                "secrets.",
                id=check.image_id[:12],
                **named,
            )
        )
    if known:
        out.append(
            tr(
                "Also in the new image of {service} (digest {digest}): {found}. Same rule at "
                "the same place as in the running image; whether the value is the same is not "
                "known.",
                found=_secrets(known),
                **named,
            )
        )
    if config:
        out.append(
            tr(
                "Settings of the image of {service}: {found}.",
                service=service,
                found=_settings(config),
            )
        )
    if known_config:
        out.append(
            tr(
                "Settings of the image of {service} as in the running image: {found}.",
                service=service,
                found=_settings(known_config),
            )
        )
    if not check.history:
        out.append(
            tr(
                "The settings of the image of {service} were checked only in part: it carries "
                "no build history.",
                service=service,
            )
        )
    return out


def _secrets(secrets: list[dict[str, str]]) -> str:
    return _listed(
        [
            tr(
                "{title} (rule {rule}, {severity}) in {where}",
                title=imagechecks.title(s),
                rule=s["rule"],
                severity=_severity(s["severity"]),
                where=tr("image configuration")
                if s["location"] == imagechecks.CONFIGURATION
                else s["location"],
            )
            for s in secrets
        ]
    )


def _settings(config: list[dict[str, str]]) -> str:
    found = []
    for item in config:
        how = imagechecks.deployment(item["id"])
        overridden = how is not None and how[0] == imagechecks.OVERRIDDEN
        named_item = {
            "title": item["title"],
            "rule": item["id"],
            "severity": _severity("LOW" if overridden else item["severity"]),
        }
        if how is None:
            text = tr("{title} (rule {rule}, {severity})", **named_item)
        elif overridden:
            text = tr(
                "{title} (rule {rule}, {severity}, overridden by the deployment)", **named_item
            )
        else:
            text = tr("{title} (rule {rule}, {severity}, limited by the deployment)", **named_item)
        found.append(text)
    return _listed(found)


def _listed(found: list[str]) -> str:
    if len(found) <= SHOWN:
        return joined(found, "; ")
    more = len(found) - SHOWN
    return joined(
        [*found[:SHOWN], tr("further findings not shown here: {count}", count=more)], "; "
    )


def _severity(value: str) -> str:
    return {
        "CRITICAL": tr("critical"),
        "HIGH": tr("high"),
        "MEDIUM": tr("medium"),
    }.get(value, tr("low"))
