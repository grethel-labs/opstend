"""Vulnerabilities in the images of applications, and which applications the internet
reaches.

Every image is scanned once per run by Trivy, which runs as a container of a fixed
digest on the leader's own machine: no scanner is installed on any machine, and the
image is named by the digest that actually runs. Trivy keeps its database in a volume.

With a vulnerability data service (see opstend.vulndata), Trivy only lists what an image
contains, as a CycloneDX document and without downloading its vulnerability database;
the service says which of it has known flaws.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from opstend.agent_rules import SCANNED_IMAGE
from opstend.core.models import Finding
from opstend.i18n import tr
from opstend.security import advisories, scanner

log = logging.getLogger("opstend.security")

TRIVY = (
    "docker.io/aquasec/trivy:0.76.2"
    "@sha256:6fa071ef8daa2e58b90cbf1710bedca91adbb3bf98693533226f442035b836a6"
)
CACHE = "opstend-trivy-cache"
# An image OpsTend built from source is in no registry. Trivy reads it where it is: the
# image's files are mounted read-only into Trivy's container, named by the image's ID.
BUILT = "built:"
MOUNTED = SCANNED_IMAGE


def built_ref(image_id: str) -> str:
    return BUILT + image_id.removeprefix("sha256:")


def _target(ref: str) -> tuple[list[str], str]:
    """How Trivy is pointed at an image: by reference, or mounted for a built one."""
    if ref.startswith(BUILT):
        mount = f"type=image,source={ref.removeprefix(BUILT)},target={MOUNTED}"
        return ["--mount", mount, TRIVY, "rootfs"], MOUNTED
    return [TRIVY, "image"], ref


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


def command(ref: str) -> list[str]:
    how, what = _target(ref)
    return [
        "podman", "run", "--rm", "--pull=missing", "-v", f"{CACHE}:/root/.cache",
        *how, "--quiet", "--format", "json", "--scanners", "vuln", what,
    ]  # fmt: skip


def bom_command(ref: str) -> list[str]:
    """List what an image contains as a CycloneDX document. With this format Trivy
    does no security scanning and downloads no vulnerability database (Trivy 0.76,
    "SBOM": `--format cyclonedx` disables security scanning).
    """
    how, what = _target(ref)
    return [
        "podman", "run", "--rm", "--pull=missing", "-v", f"{CACHE}:/root/.cache",
        *how, "--quiet", "--format", "cyclonedx", what,
    ]  # fmt: skip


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


async def _trivy(runner: Any, argv: list[str], ref: str) -> tuple[dict[str, Any] | None, str]:
    """Trivy's JSON answer for one image, or why there is none."""
    result = await runner.run(argv, check=False, timeout=1800)
    if result.code != 0 or not result.stdout.strip():
        reason = (result.stderr.strip().splitlines() or ["no answer"])[-1][:200]
        log.warning("could not scan %s: %s", ref, reason)
        return None, reason
    try:
        return scanner.load_trivy_json(result.stdout), ""
    except (ValueError, json.JSONDecodeError):
        return None, "unreadable report"


async def _first(
    runners: list[Any], argv: list[str], ref: str
) -> tuple[dict[str, Any] | None, str]:
    """Try the machines in order until one lists the image; the first reason otherwise."""
    first = "no machine can run the scanner"
    for i, runner in enumerate(runners):
        report, reason = await _trivy(runner, argv, ref)
        if report is not None:
            return report, ""
        if i == 0:
            first = reason
    return None, first


def _runners(runner: Any, where: dict[str, list[Any]] | None, ref: str) -> list[Any]:
    found = list((where or {}).get(ref, []))
    if runner is not None and runner not in found:
        found.append(runner)
    return found


async def scan(
    runner: Any, workloads: list[dict[str, Any]], where: dict[str, list[Any]] | None = None
) -> list[Finding]:
    """Findings for every application, each finding on `workload/<id>`. `where`: per
    image, the machines to scan it on first (those that run it); then `runner`."""
    out: list[Finding] = []
    for ref, owners in images(workloads).items():
        report, reason = await _first(_runners(runner, where, ref), command(ref), ref)
        if report is None:
            out += _not_scanned(ref, owners, reason)
            continue
        for owner in owners:
            out += scanner.parse_trivy(report, f"workload/{owner}")
    return out


async def scan_with_service(
    runner: Any,
    workloads: list[dict[str, Any]],
    service: advisories.Client,
    where: dict[str, list[Any]] | None = None,
) -> tuple[list[Finding], list[advisories.Coverage]]:
    """The same with a vulnerability data service: Trivy lists the contents of each
    image, the service says what is known about them. Raises `advisories.Unavailable`
    when the service fails; an image that cannot be listed is a gap of its applications.
    """
    out: list[Finding] = []
    coverage: list[advisories.Coverage] = []
    for ref, owners in images(workloads).items():
        bom, reason = await _first(_runners(runner, where, ref), bom_command(ref), ref)
        if bom is None or bom.get("bomFormat") != "CycloneDX":
            out += _not_scanned(ref, owners, reason or "not a CycloneDX document")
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
