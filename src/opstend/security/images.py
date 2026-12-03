"""Vulnerabilities in the images of applications, and which applications the internet
reaches.

Every image is scanned once per run by Trivy, which runs as a container of a fixed
digest on the leader's own machine: no scanner is installed on any machine, and the
image is named by the digest that actually runs. Trivy keeps its database in a volume.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from opstend.core.models import Finding
from opstend.security import scanner

log = logging.getLogger("opstend.security")

TRIVY = (
    "docker.io/aquasec/trivy:0.76.2"
    "@sha256:6fa071ef8daa2e58b90cbf1710bedca91adbb3bf98693533226f442035b836a6"
)
CACHE = "opstend-trivy-cache"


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
            ref = pins.get(service["name"]) or service.get("image")
            if ref:
                found.setdefault(ref, [])
                if w["id"] not in found[ref]:
                    found[ref].append(w["id"])
    return found


def command(ref: str) -> list[str]:
    return [
        "podman", "run", "--rm", "--pull=missing", "-v", f"{CACHE}:/root/.cache",
        TRIVY, "image", "--quiet", "--format", "json", "--scanners", "vuln", ref,
    ]  # fmt: skip


async def scan(runner: Any, workloads: list[dict[str, Any]]) -> list[Finding]:
    """Findings for every application, each finding on `workload/<id>`."""
    out: list[Finding] = []
    for ref, owners in images(workloads).items():
        result = await runner.run(command(ref), check=False, timeout=1800)
        if result.code != 0 or not result.stdout.strip():
            reason = (result.stderr.strip().splitlines() or ["no answer"])[-1][:200]
            log.warning("could not scan %s: %s", ref, reason)
            out += [
                scanner.coverage_gap(f"workload/{w}", f"Image {ref} not scanned: {reason}")
                for w in owners
            ]
            continue
        try:
            report = scanner.load_trivy_json(result.stdout)
        except (ValueError, json.JSONDecodeError):
            out += [
                scanner.coverage_gap(f"workload/{w}", f"Image {ref}: unreadable report")
                for w in owners
            ]
            continue
        for owner in owners:
            out += scanner.parse_trivy(report, f"workload/{owner}")
    return out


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
