"""Run the security scans for every managed Linux host (Proxmox hosts included)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from opstend.adapters.linux import Linux
from opstend.adapters.runner import CommandError
from opstend.core.models import Finding
from opstend.i18n import tr
from opstend.security import advisories, scanner
from opstend.security.cache import Cache

log = logging.getLogger("opstend.security")


@dataclass
class HostScan:
    target: str
    findings: list[Finding]
    complete: bool
    coverage: list[advisories.Coverage] = field(default_factory=list)


async def scan_host(
    host: Linux,
    client: httpx.AsyncClient,
    *,
    service: advisories.Client | None = None,
    cache: Cache | None = None,
) -> HostScan:
    """Vulnerabilities and hardening for one host.

    Built in: Trivy on the host if it is installed, else osv.dev. With `service`, the
    list of installed packages goes to the vulnerability data service instead; when it
    fails, `advisories.Unavailable` is raised and nothing of this host is decided.
    """
    facts = await host.detect()
    if service is not None:
        found = await _with_service(host, facts.os, service)
    else:
        found = await _built_in(host, facts.os, client, cache)
    try:
        sshd = scanner.parse_sshd_t((await host.runner.run(["sshd", "-T"], check=False)).stdout)
        nft = (await host.runner.run(["nft", "list", "ruleset"], check=False)).stdout
        listening = scanner.parse_ss((await host.runner.run(["ss", "-Htlnp"], check=False)).stdout)
        auto = await _auto_updates(host)
        found.findings += scanner.hardening_findings(host.host_id, sshd, nft, listening, auto)
    except (CommandError, OSError, PermissionError) as exc:
        found.complete = False
        found.findings.append(
            scanner.coverage_gap(
                host.host_id,
                tr("Hardening checks failed: {error}", error=str(exc)),
                part="hardening",
                advice=tr("Check that OpsTend's agent runs on this host and can be reached."),
            )
        )
    return found


async def _built_in(
    host: Linux, os_release: dict[str, str], client: httpx.AsyncClient, cache: Cache | None
) -> HostScan:
    if os_release.get("ID") == "arch":
        return await _arch(host, client)
    trivy = await host.runner.run(
        ["trivy", "rootfs", "--quiet", "--scanners", "vuln", "--format", "json", "/"],
        check=False,
        timeout=1800,
    )
    if trivy.code == 0 and trivy.stdout.strip():
        report = scanner.load_trivy_json(trivy.stdout)
        return HostScan(host.host_id, scanner.parse_trivy(report, host.host_id), True)
    ecosystem, packages = await host.installed()
    osv_eco = scanner.osv_ecosystem(ecosystem, os_release)
    if not osv_eco or not packages:
        return HostScan(host.host_id, [scanner.no_source(host.host_id, os_release)], False)
    try:
        found = await scanner.osv_scan(
            client,
            osv_eco,
            packages,
            host.host_id,
            cache,
            own=scanner.own_release(os_release),
            system=os_release.get("PRETTY_NAME") or osv_eco,
        )
    except (httpx.HTTPError, ValueError) as exc:
        gap = scanner.coverage_gap(
            host.host_id,
            tr("OSV not reachable: {error}", error=str(exc) or type(exc).__name__),
            part="packages",
            advice=tr(
                "Let the leading node reach api.osv.dev, or connect a vulnerability data "
                "service under Applications, System services."
            ),
        )
        return HostScan(host.host_id, [gap], False)
    return HostScan(host.host_id, found, True)


async def _arch(host: Linux, client: httpx.AsyncClient) -> HostScan:
    """Arch Linux: OSV and Trivy know nothing of it; its own security tracker does."""
    _, packages = await host.installed()
    try:
        found = await scanner.arch_scan(client, packages, host.host_id)
    except (httpx.HTTPError, ValueError) as exc:
        gap = scanner.coverage_gap(
            host.host_id,
            tr(
                "The Arch Linux security tracker is not reachable: {error}",
                error=str(exc) or type(exc).__name__,
            ),
            part="packages",
            advice=tr("Let the leading node reach security.archlinux.org."),
        )
        return HostScan(host.host_id, [gap], False)
    return HostScan(host.host_id, found, True)


async def _with_service(
    host: Linux, os_release: dict[str, str], service: advisories.Client
) -> HostScan:
    ecosystem, packages = await host.installed()
    osv_eco = scanner.osv_ecosystem(ecosystem, os_release)
    if not osv_eco or not packages:
        return HostScan(host.host_id, [scanner.no_source(host.host_id, os_release)], False)
    report = await service.report(
        [{"ecosystem": osv_eco, "name": name, "version": version} for name, version in packages]
    )
    name = os_release.get("PRETTY_NAME") or osv_eco
    notes: list[Finding] = []
    own = scanner.own_release(os_release)
    if own is not None:
        report.findings, unknown = await own_release_only(service, report.findings, own)
        notes = scanner.other_releases(host.host_id, unknown, name)
    gaps = advisories.gaps(report, host.host_id, name)
    return HostScan(
        host.host_id,
        [
            *advisories.findings(report, host.host_id),
            *notes,
            *gaps,
            *advisories.unsupported(report, host.host_id, name),
        ],
        not gaps,
        report.coverage,
    )


async def own_release_only(
    service: advisories.Client, items: list[dict[str, Any]], own: Callable[[str], bool]
) -> tuple[list[dict[str, Any]], int]:
    """The findings of a report that the records say for this release (see
    `scanner.own_release`), with the fixed version of this release, and the number of
    records that name no entry for it: those are unknown, never flaws.
    """
    records: dict[str, dict[str, Any] | None] = {}
    limit = asyncio.Semaphore(8)

    async def fetch(vuln_id: str) -> None:
        async with limit:
            records[vuln_id] = await service.vuln(vuln_id)

    ids = {str(item.get("id") or "") for item in items} - {""}
    await asyncio.gather(*(fetch(vuln_id) for vuln_id in ids))
    kept, unknown = [], set()
    for item in items:
        part = item.get("package")
        package: dict[str, Any] = part if isinstance(part, dict) else {}
        name, version = str(package.get("name") or ""), str(package.get("version") or "")
        record = records.get(str(item.get("id") or ""))
        said = scanner.applies(record, name, version, own) if record else None
        if said is None:
            unknown.add((str(item.get("id")), name))
        if not said or record is None:
            continue
        fixed = scanner.fixed_in(record, name, own_release=own)
        kept.append({**item, "fixed": [fixed] if fixed else []})
    return kept, len(unknown)


async def _auto_updates(host: Linux) -> bool:
    m = host.facts.manager
    if m == "apt":
        enabled = await host.runner.run(
            ["systemctl", "is-enabled", "unattended-upgrades.service"], check=False
        )
        return enabled.stdout.strip() == "enabled"
    if m == "dnf":
        enabled = await host.runner.run(
            ["systemctl", "is-enabled", "dnf-automatic.timer"], check=False
        )
        return enabled.stdout.strip() == "enabled"
    # OpsTend itself patches these hosts in the maintenance window.
    return True
