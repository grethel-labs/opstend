"""New versions of applications: finding them, and recording what runs.

What counts as an update is decided by fixed rules, not by a model:

* **rebuild:** the same tag now points to a different image (often security fixes in
  the base image).
* **patch** and **minor:** a newer tag of the same shape and variant, ``2.2.3`` to
  ``2.2.5`` or ``2.3.0``, never ``2.4`` or ``2.3.0-alpine``. The adapter's ``update``
  field says how far this goes.
* **major:** a newer first number. It is only ever offered to a person; such versions
  often change how data is stored.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from enum import StrEnum

from pydantic import Field

from opstend.adapters.runner import Runner
from opstend.core.models import Localized, Stored, utcnow
from opstend.security.candidates import (
    ImageCheck,
    awaiting,
    carried,
    running_refs,
    wanted,
)
from opstend.workloads.backends import backend_for
from opstend.workloads.models import Workload
from opstend.workloads.registry import (
    Registry,
    RegistryError,
    image_parts,
    parse_version,
    tag_and_digest,
)

log = logging.getLogger("opstend.updates")

KIND = "app_update"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
LEVELS = ("none", "patch", "minor", "major")


class UpdateKind(StrEnum):
    REBUILD = "rebuild"
    PATCH = "patch"
    MINOR = "minor"
    MAJOR = "major"


# What installs itself where the application allows automatic updates.
FIXES = (UpdateKind.REBUILD, UpdateKind.PATCH)


class ImageUpdate(Stored):
    service: str
    current: str
    candidate: str
    kind: UpdateKind
    # A newer release of software OpsTend builds from source: the commit of its tag. The
    # image does not exist yet; installing the update builds it first.
    commit: str | None = None
    version: str | None = None


class Failure(Localized):
    reason: str
    at: datetime = Field(default_factory=utcnow)
    # No trial on a copy was possible: the application's downloads could not be copied
    # beside it. A person may then update without the trial (`jobs.PERSON`).
    no_trial: bool = False


# So often OpsTend tries a version by itself whose trial could not take place.
TRIES = 3


class Interruption(Localized):
    """Trials of a version that could not take place, because another node stayed away
    while the data was copied: nothing is known about the version (`copying`)."""

    reason: str  # of the last one
    count: int = 1
    at: datetime = Field(default_factory=utcnow)  # of the last one


class AppUpdates(Localized):
    """What is newer than what one application runs. The id is the application's."""

    id: str
    items: list[ImageUpdate] = Field(default_factory=list)
    checked_at: datetime = Field(default_factory=utcnow)
    error: str = ""
    # Candidates that did not work, by "service image". They are not tried again by
    # themselves; a person may.
    failed: dict[str, Failure] = Field(default_factory=dict)
    # Candidates whose trials could not take place, by the same keys. They are tried again
    # by themselves, up to `TRIES` times in all; then they wait for a person (`held`).
    interrupted: dict[str, Interruption] = Field(default_factory=dict)
    # Digests of the images a newer version of the adapter names by tag alone, as the
    # registry gave them: an adapter update names exact bytes (see workloads.redefine).
    adapter_digests: dict[str, str] = Field(default_factory=dict)
    # What is inside the offered registry images, by candidate (adapter images: by
    # "name@digest"), appended after the offer is stored (`security.candidates`).
    checks: dict[str, ImageCheck] = Field(default_factory=dict)
    # The same for the images that run now, by service: an offer is told against them.
    running: dict[str, ImageCheck] = Field(default_factory=dict, exclude_if=lambda v: not v)
    # OpsTend's own proposal waits for the check until then, at the latest.
    checking_until: datetime | None = None

    def due(self) -> list[ImageUpdate]:
        """What can be installed next: no major versions, nothing that already failed or
        could not be tried too often, and no release built from source, which always waits
        for a person."""
        return [
            i
            for i in self.items
            if i.kind != UpdateKind.MAJOR
            and i.commit is None
            and f"{i.service} {i.candidate}" not in self.failed
            and self.held(f"{i.service} {i.candidate}") is None
        ]

    def held(self, *keys: str) -> Interruption | None:
        """The interruption because of which one of these is not tried again by itself."""
        found = [self.interrupted[k] for k in keys if k in self.interrupted]
        return next((i for i in found if i.count >= TRIES), None)


def reference(image: str) -> tuple[str, str]:
    """("registry/name", tag) of an image. An image pinned by digest keeps its tag
    (`name:1.2@sha256:…`), so its version is still known; only a bare digest has none.
    """
    registry, repository, suffix = image_parts(image)
    return f"{registry}/{repository}", tag_and_digest(suffix)[0]


def pinned(image: str) -> bool:
    """Whether the image is named by its digest: then exactly that image runs."""
    return bool(tag_and_digest(image_parts(image)[2])[1])


def _shape(tag: str) -> tuple[bool, int, str] | None:
    parsed = parse_version(tag)
    if parsed is None or parsed[0][0] >= 10000:  # dates are not versions
        return None
    return tag.startswith("v"), len(parsed[0]), parsed[1]


def newer(tag: str, tags: list[str], level: str = "minor") -> list[tuple[UpdateKind, str]]:
    """The newest tag within the allowed level, and the newest tag beyond it if any: a
    new major version, or a newer version than the adapter's `update` level lets in by
    itself. The second is offered only for a person to choose (`UpdateKind.MAJOR`).
    """
    shape = _shape(tag)
    here = parse_version(tag)
    if shape is None or here is None or level == "none":
        return []
    numbers = here[0]
    within: list[tuple[tuple[int, ...], str]] = []
    majors: list[tuple[tuple[int, ...], str]] = []
    for other in tags:
        if _shape(other) != shape:
            continue
        found = parse_version(other)
        if found is None or found[0] <= numbers:
            continue
        if found[0][0] != numbers[0] or (level == "patch" and found[0][:2] != numbers[:2]):
            majors.append((found[0], other))
        else:
            within.append((found[0], other))
    out: list[tuple[UpdateKind, str]] = []
    if within:
        best, name = max(within)
        patch = len(numbers) > 2 and best[:2] == numbers[:2]
        out.append((UpdateKind.PATCH if patch else UpdateKind.MINOR, name))
    if majors:
        out.append((UpdateKind.MAJOR, max(majors)[1]))
    return out


async def pins(w: Workload, runner: Runner) -> dict[str, str]:
    """The exact image of every container, as references that can be pulled again."""
    out: dict[str, str] = {}
    for service in w.services:
        if not service.image or service.image_id:
            continue  # a built image is named by its ID already
        digest = await backend_for(w).image_digest(runner, w.container(service.name))
        if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            out[service.name] = f"{reference(service.image)[0]}@{digest}"
    return out


async def find(
    w: Workload,
    level: str,
    registry: Registry,
    runner: Runner,
    previous: AppUpdates | None = None,
    adapter_images: list[str] | None = None,
) -> AppUpdates:
    """Newer images within `level`, and the digests of `adapter_images`: the images a
    newer version of the adapter names by tag alone."""
    found = AppUpdates(
        id=w.id,
        failed=previous.failed if previous else {},
        interrupted=previous.interrupted if previous else {},
    )
    problems = []
    for image in adapter_images or []:
        try:
            found.adapter_digests[image] = await registry.digest(image)
        except RegistryError as exc:
            problems.append(f"{image}: {exc}")
    for service in w.services:
        if not service.image:
            continue
        name, tag = reference(service.image)
        if not tag or name.startswith("localhost/"):
            continue
        try:
            versions = newer(tag, await registry.tags(service.image), level)
            for kind, candidate in versions:
                # Offered by its digest: what a person approves is exactly what is pulled.
                digest = await registry.digest(f"{name}:{candidate}")
                found.items.append(
                    ImageUpdate(
                        service=service.name,
                        current=service.image,
                        candidate=f"{name}:{candidate}@{digest}",
                        kind=kind,
                    )
                )
            # A tag that moved is offered as a rebuild, unless the image is pinned by
            # its digest: then exactly that image is meant, and only a new version counts.
            if (
                not any(kind != UpdateKind.MAJOR for kind, _ in versions)
                and level != "none"
                and not pinned(service.image)
            ):
                running = w.pins.get(service.name) or service.image
                known = await backend_for(w).local_digests(runner, running)
                latest = await registry.digest(service.image)
                if known and latest not in known:
                    found.items.append(
                        ImageUpdate(
                            service=service.name,
                            current=service.image,
                            candidate=f"{name}:{tag}@{latest}",
                            kind=UpdateKind.REBUILD,
                        )
                    )
        except RegistryError as exc:
            problems.append(f"{service.name}: {exc}")
    found.error = "; ".join(problems)[:500]
    # What was checked stays for what is still offered (`security.candidates`).
    if previous is not None:
        offered = wanted(found.model_dump(mode="json"))
        found.checks = {k: v for k, v in previous.checks.items() if k in offered}
        found.running = carried(previous, running_refs(w.model_dump(mode="json")))
    found.checking_until = awaiting(found.model_dump(mode="json"), found.checked_at)
    # A failed rebuild may be tried again once the tag points somewhere new.
    candidates = {f"{i.service} {i.candidate}" for i in found.items}
    found.failed = {
        k: v for k, v in found.failed.items() if k in candidates or k.startswith("adapter ")
    }
    found.interrupted = {
        k: v for k, v in found.interrupted.items() if k in candidates or k.startswith("adapter ")
    }
    return found


def from_source(
    w: Workload, adapter_id: str, version: str | None, tags: list[tuple[str, str]], level: str
) -> list[ImageUpdate]:
    """Newer releases of software built from source, as updates of each built service.
    Only when the running build is a release (has a version) can a newer one be told."""
    from opstend.builder.image import image_name

    if not version:
        return []
    commits = dict(tags)
    out = []
    for kind, tag in newer(version, list(commits), level):
        for service in w.services:
            if service.image_id and service.image:
                out.append(
                    ImageUpdate(
                        service=service.name,
                        current=service.image,
                        candidate=image_name(adapter_id, service.name, commits[tag], tag),
                        kind=kind,
                        commit=commits[tag],
                        version=tag,
                    )
                )
    return out


def updated(w: Workload, images: dict[str, str]) -> Workload:
    """`w` with new images for some services. Only the version may change, never the image.

    A new version comes with the digest it was offered with (`name:tag@sha256:…`), and
    exactly that image is pulled, whatever the tag points to by then. An image that was
    named by its digest (every system service's) stays named so. One that was named by
    its tag alone keeps the tag, and the digest goes into its pins, which say what runs.
    """
    out = w.model_copy(deep=True)
    services = {s.name: s for s in out.services}
    for name, image in images.items():
        service = services.get(name)
        if service is None or not service.image:
            raise ValueError(f"no service {name}")
        repository, tag = reference(image)
        digest = tag_and_digest(image_parts(image)[2])[1]
        if repository != reference(service.image)[0] or not tag:
            raise ValueError(f"{image} is not another version of {service.image}")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", tag):
            raise ValueError(f"{tag} is not a version")
        if digest and not DIGEST.fullmatch(digest):
            raise ValueError(f"{digest} is not a digest")
        if pinned(service.image):
            if not digest:
                raise ValueError(f"{image} is not named by its digest, as {service.image} is")
            service.image = f"{repository}:{tag}@{digest}"
            out.pins.pop(name, None)  # the image names what runs
        elif digest:
            service.image = f"{repository}:{tag}"
            out.pins[name] = f"{repository}@{digest}"
        else:  # a job from before versions were offered by digest
            service.image = f"{repository}:{tag}"
            out.pins.pop(name, None)  # take what the tag points to now
    return out


async def moved(images: dict[str, str], registry: Registry) -> list[str]:
    """The new versions whose tag no longer points to the digest they were offered with:
    the preview showed other bytes than the tag means now. One the registry cannot be
    asked about is not counted: the digest still names exactly what was approved.
    """
    from opstend.builder.image import BUILT

    out = []
    for service, image in sorted(images.items()):
        tag, digest = tag_and_digest(image_parts(image)[2])
        if not tag or not digest or image.startswith(BUILT):
            continue  # a built image is named by its image ID, which no registry knows
        try:
            now = await registry.digest(image)
        except RegistryError as exc:
            log.info("could not ask whether %s moved: %s", image, exc)
            continue
        if now != digest:
            out.append(f"{service} {tag}")
    return out
