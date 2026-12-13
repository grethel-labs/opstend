"""Vulnerabilities in the images of applications, and which applications the internet
reaches.

Every image is looked at once per run by Trivy, which runs as a container of a fixed
digest where the image runs (the leader's own machine as the last resort): no scanner
is installed on any machine, and the image is named by the digest that actually runs.
Trivy only lists what an image contains, as a CycloneDX document and without
downloading a vulnerability database; the vulnerability data service (see
opstend.vulndata) says which of it has known flaws.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from opstend.agent_rules import SCANNED_IMAGE
from opstend.core.models import Finding, FindingKind
from opstend.i18n import tr
from opstend.security import advisories, imagechecks, isolated, scanner

log = logging.getLogger("opstend.security")

TRIVY = (
    "docker.io/aquasec/trivy:0.76.2"
    "@sha256:6fa071ef8daa2e58b90cbf1710bedca91adbb3bf98693533226f442035b836a6"
)
# An image OpsTend built from source is in no registry. Trivy reads it where it is: the
# image's files are mounted read-only into Trivy's container, named by the image's ID.
BUILT = isolated.BUILT
MOUNTED = SCANNED_IMAGE


def built_ref(image_id: str) -> str:
    return BUILT + image_id.removeprefix("sha256:")


def images(workloads: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Image reference -> the applications that run it. Exactly what runs: the pinned
    digest when it is known.
    """
    found: dict[str, list[str]] = {}
    for w in workloads:
        if w.get("state") in ("removed", "draft"):
            continue
        pins = w.get("pins") or {}
        for service in w.get("services", []):
            built = service.get("image_id")
            ref = built_ref(built) if built else pins.get(service["name"]) or service.get("image")
            if ref:
                found.setdefault(ref, [])
                if w["id"] not in found[ref]:
                    found[ref].append(w["id"])
    return found


def _advice(kind: str) -> str | None:
    """What to do about a scan that could not be done, by what went wrong."""
    return {
        "unsupported": tr(
            "OpsTend's scanner reads Linux images only; nothing is known about this one."
        ),
        "timeout": tr(
            "The image may be very large or the machine busy; the next scan tries again."
        ),
        "failed": tr(
            "The scanner could not read this image. Look at the image; the next scan tries again."
        ),
        "refused": tr(
            "The machine's agent refused the scanner's command. Update OpsTend on that machine."
        ),
    }.get(kind)


def _not_scanned(
    ref: str, owners: list[str], reason: str, advice: str | None = None
) -> list[Finding]:
    return [
        scanner.coverage_gap(
            f"workload/{w}",
            tr("Image {image} not scanned: {reason}", image=ref, reason=reason),
            part=f"image:{ref}",
            advice=advice
            or tr(
                "Check that the leading node can pull this image from its registry; the next "
                "scan tries again."
            ),
        )
        for w in owners
    ]


async def image_bom(runner: Any, reference: str) -> tuple[dict[str, Any] | None, str]:
    """List the components of a single image using the same constrained scanner as fleet
    scans (see opstend.security.isolated)."""
    done = await isolated.scan(runner, TRIVY, reference, isolated.SBOM)
    if done.report is None or done.report.get("bomFormat") != "CycloneDX":
        return None, done.reason or "not a CycloneDX document"
    return done.report, ""


async def scan_image(
    runners: list[Any],
    ref: str,
    mode: isolated.Mode = isolated.SBOM,
    known: Any = None,
) -> isolated.Outcome:
    """Try the machines in order until one reads the image; the first one's outcome
    otherwise."""
    first = isolated.Outcome(kind="missing", reason="no machine can run the scanner")
    for i, runner in enumerate(runners):
        done = await isolated.scan(runner, TRIVY, ref, mode, known)
        if done.ok:
            return done
        if i == 0:
            first = done
    return first


def _runners(runner: Any, where: dict[str, list[Any]] | None, ref: str) -> list[Any]:
    found = list((where or {}).get(ref, []))
    if runner is not None and runner not in found:
        found.append(runner)
    return found


async def scan_with_service(
    runner: Any,
    workloads: list[dict[str, Any]],
    service: advisories.Client,
    where: dict[str, list[Any]] | None = None,
) -> tuple[list[Finding], list[advisories.Coverage]]:
    """Findings for every application, each on `workload/<id>`: Trivy lists the
    contents of each image, the service says what is known about them. `where`: per
    image, the machines to list it on first (those that run it); then `runner`. Raises `advisories.Unavailable`
    when the service fails; an image that cannot be listed is a gap of its applications.
    """
    out: list[Finding] = []
    coverage: list[advisories.Coverage] = []
    for ref, owners in images(workloads).items():
        done = await scan_image(_runners(runner, where, ref), ref)
        bom = done.report
        if bom is None or bom.get("bomFormat") != "CycloneDX":
            out += _not_scanned(
                ref,
                owners,
                done.reason or "not a CycloneDX document",
                _advice(done.kind),
            )
            continue
        try:
            report = await service.report_bom(bom)
        except advisories.Unavailable as exc:
            # The service answers, but not for this document: a gap of this image only.
            if not isinstance(exc, advisories.TooLarge) and exc.status != 422:
                raise
            out += _not_scanned(
                ref,
                owners,
                tr("the vulnerability data service did not take its list of contents ({reason})",
                   reason=exc.reason),
                tr("Look at the logs of the service; the next scan tries again."),
            )  # fmt: skip
            continue
        coverage += report.coverage
        for owner in owners:
            out += advisories.findings(report, f"workload/{owner}")
            out += advisories.gaps(report, f"workload/{owner}", ref)
            out += advisories.notes(report, f"workload/{owner}", ref)
            out += advisories.unsupported(report, f"workload/{owner}", ref)
    return out, coverage


@dataclass
class Checked:
    findings: list[Finding] = field(default_factory=list)
    unknown: set[tuple[str, str]] = field(default_factory=set)  # (target, kind) not completed


async def check_images(
    runner: Any, workloads: list[dict[str, Any]], where: dict[str, list[Any]] | None = None
) -> Checked:
    """Secrets in the files and the configuration of every image that runs. Needs no
    vulnerability data: it runs when the Advisories service is offline, too. A check that
    did not complete is a gap of the applications that run the image, never a clean
    result; findings known before stay for those applications.
    """
    out = Checked()
    for ref, owners in images(workloads).items():
        done = await scan_image(
            _runners(runner, where, ref),
            ref,
            imagechecks.CHECKS,
            lambda image_id: _known(image_id),
        )
        if done.report is None:
            for owner in owners:
                out.findings.append(imagechecks.not_checked(f"workload/{owner}", ref, done))
                out.unknown.add((f"workload/{owner}", FindingKind.CONFIGURATION.value))
            continue
        checks = imagechecks.from_report(done.report)
        imagechecks.remember(checks)
        for owner in owners:
            out.findings += imagechecks.secret_findings(checks, f"workload/{owner}", ref)
            out.findings += imagechecks.config_findings(checks, f"workload/{owner}", ref)
            if not checks.history:
                out.findings.append(imagechecks.no_history(f"workload/{owner}", ref))
    return out


def _known(image_id: str) -> dict[str, Any] | None:
    found = imagechecks.remembered(image_id)
    return None if found is None else {
        "image_id": found.image_id, "secrets": found.secrets, "config": found.config,
        "history": found.history,
    }  # fmt: skip


def reached_from_the_internet(
    workloads: list[dict[str, Any]],
    nodes: list[dict[str, Any]],
    publications: list[dict[str, Any]] | None = None,
    entries: set[str] | None = None,
) -> set[str]:
    """`workload/<id>` of applications the internet reaches. These are facts, not the
    label on a port:

    * an application with a public entry that is live and open to addresses outside
      private networks (through OpsTend's entry or a reverse proxy of your own),
    * the public entry itself,
    * an application that offers a port on a machine at another site, which has no
      local network in front of it (a rented server).

    A port declared `public` without an entry is reachable in the local network only.
    """
    abroad = {n.get("host_id") for n in nodes if (n.get("labels") or {}).get("external") == "yes"}
    published = {
        p.get("workload_id")
        for p in publications or []
        if p.get("state", "live") == "live" and open_to_the_internet(p.get("access") or [])
    }
    out = set()
    for w in workloads:
        if w.get("state") == "removed":
            continue
        levels = {p.get("exposure") for s in w.get("services", []) for p in s.get("ports", [])}
        offers = bool(levels & {"lan", "public"})
        if (
            w["id"] in published
            or w["id"] in (entries or set())
            or (offers and w.get("host_id") in abroad)
        ):
            out.add(f"workload/{w['id']}")
    return out


def open_to_the_internet(ranges: list[str]) -> bool:
    """Whether a public entry limited to `ranges` lets addresses of the internet in."""
    import ipaddress

    if not ranges:
        return True
    for value in ranges:
        try:
            if ipaddress.ip_network(value, strict=False).is_global:
                return True
        except ValueError:
            continue
    return False
