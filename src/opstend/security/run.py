"""Run the security scans for every managed Linux host (Proxmox hosts included)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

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
        found = await scanner.osv_scan(client, osv_eco, packages, host.host_id, cache)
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
    gaps = advisories.gaps(report, host.host_id, name)
    return HostScan(
        host.host_id,
        [
            *advisories.findings(report, host.host_id),
            *gaps,
            *advisories.unsupported(report, host.host_id, name),
        ],
        not gaps,
        report.coverage,
    )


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
