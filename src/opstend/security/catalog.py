"""Assess published catalog images by digest before installing an application."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from opstend import i18n, vulndata
from opstend.adapters.runner import Runner
from opstend.core.jobs import Context, FunctionAction, JobError, JobState, Step
from opstend.core.models import Host, Platform, utcnow
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.security import advisories, images
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.registry import Registry, RegistryError
from opstend.workloads.updates import pinned

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "adapter.assess"
MAX_IMAGES = 8
MAX_LICENSES = 100
MAX_FINDINGS = 50
SPDX_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\-+]{0,79}")


def adapter_revision(adapter: Adapter) -> str:
    content = json.dumps(adapter.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


def approved_images(
    store: Store, adapter: Adapter, assessment_id: str, host: str | None
) -> tuple[str, dict[str, str]]:
    """Use exactly what was assessed, on the host that assessed it."""
    job = store.get("job", assessment_id) or {}
    steps = job.get("steps") or []
    step = steps[0] if len(steps) == 1 else {}
    report = step.get("output") or {}
    params = step.get("params") or {}
    checked = advisories.moment(report.get("checked_at"))
    now = utcnow()
    assessed_host = params.get("host")
    if (
        job.get("state") != JobState.SUCCEEDED
        or step.get("action") != ACTION
        or params.get("adapter") != adapter.id
        or not assessed_host
        or (host is not None and host != assessed_host)
        or report.get("adapter_revision") != adapter_revision(adapter)
        or checked is None
        or not now - timedelta(hours=24) <= checked <= now
    ):
        raise JobError(tr("Choose a current image assessment for this adapter and host."))
    if report.get("blocked"):
        raise JobError(
            tr(
                "Installation refused because the image assessment found a critical or known exploited vulnerability."
            )
        )
    artifacts = report.get("artifacts") or {}
    if not report.get("complete") or set(artifacts) != {s.name for s in adapter.services}:
        raise JobError(
            tr("Installation needs a complete vulnerability assessment for every image.")
        )
    selected = {name: record.get("image", "") for name, record in artifacts.items()}
    if not all(pinned(reference) for reference in selected.values()):
        raise JobError(
            tr("Installation needs a complete vulnerability assessment for every image.")
        )
    return assessed_host, selected


def license_ids(bom: dict[str, Any]) -> tuple[list[str], int, int]:
    """Observations about components, independent of the application's own license."""
    licenses = set()
    known = 0
    components = bom.get("components") or []
    if not isinstance(components, list):
        return [], 0, 0
    for component in components:
        if not isinstance(component, dict) or not isinstance(component.get("licenses"), list):
            continue
        declared = set()
        for entry in component["licenses"]:
            license = entry.get("license") if isinstance(entry, dict) else None
            ident = license.get("id") if isinstance(license, dict) else None
            if isinstance(ident, str) and SPDX_ID.fullmatch(ident):
                declared.add(ident)
        if declared:
            known += 1
            licenses.update(declared)
    return sorted(licenses)[:MAX_LICENSES], known, len(components)


async def assessment(
    runner: Runner, reference: str, service: advisories.Client | None
) -> dict[str, Any]:
    entry: dict[str, Any] = {"image": reference}
    bom, _reason = await images.image_bom(runner, reference)
    if bom is None:
        return {**entry, "state": "sbom_unavailable"}
    licenses, licensed, count = license_ids(bom)
    entry.update(licenses=licenses, components=count, components_with_license=licensed)
    if service is None:
        return {**entry, "state": "vulnerability_service_unconfigured"}
    try:
        report = await service.report_bom(bom)
    except advisories.Unavailable:
        return {**entry, "state": "vulnerability_service_unavailable"}
    findings = advisories.findings(report, reference)
    findings.sort(
        key=lambda finding: (finding.kev, advisories.ORDER.index(finding.severity)), reverse=True
    )
    covered = bool(count and report.coverage) and all(c.source != "none" for c in report.coverage)
    blocked = any(finding.kev or finding.severity == "critical" for finding in findings)
    return {
        **entry,
        "state": "covered" if covered else "partial_coverage",
        "blocked": blocked,
        "findings_total": len(findings),
        "findings": [finding.model_dump(mode="json") for finding in findings[:MAX_FINDINGS]],
        "coverage": [asdict(item) for item in report.coverage],
    }


class CatalogAssessment:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.registry = Registry()
        rt.registry.register(
            FunctionAction(
                ACTION, Category.DEPLOY, describe=self.describe, execute=self.run, facts=self.facts
            )
        )

    def step(self, adapter: str, host: str) -> Step:
        return Step(action=ACTION, params={"adapter": adapter, "host": host})

    def prepare(self, params: dict[str, Any]) -> tuple[Adapter, Host, str, Runner]:
        if self.rt.demo:
            raise JobError(tr("This action is only available on a real system."))
        found = self.rt.adapters().get(params["adapter"])
        if found is None:
            raise JobError(tr("Adapter not found"))
        if (
            found.status not in (AdapterStatus.CURATED, AdapterStatus.APPROVED)
            or found.build
            or not 1 <= len(found.services) <= MAX_IMAGES
            or any(not service.image or service.image_id for service in found.services)
        ):
            raise JobError(tr("Choose a curated or approved adapter with published images."))
        host = next((h for h in self.rt.fleet().hosts() if h.id == params["host"]), None)
        runner = self.rt.host_runner(params["host"])
        if host is None or host.platform != Platform.LINUX or runner is None:
            raise JobError(tr("Choose a reachable Linux host."))
        arch = next((tag[5:] for tag in host.tags if tag.startswith("arch=")), "amd64")
        if arch not in found.architectures:
            raise JobError(tr("The images do not support this host's architecture."))
        return found, host, arch, runner

    def describe(self, params: dict[str, Any]) -> str:
        found, host, arch, _runner = self.prepare(params)
        return tr(
            "Assess image contents and vulnerabilities for {application} {version} on {host} ({arch})",
            application=found.name,
            version=found.version,
            host=host.name,
            arch=arch,
        )

    def facts(self, params: dict[str, Any], _store: Store) -> Any:
        adapter = self.rt.adapters().get(params["adapter"])
        host = next((h for h in self.rt.fleet().hosts() if h.id == params["host"]), None)
        return [
            params,
            adapter.model_dump(mode="json") if adapter else None,
            (host.platform, host.address, [tag for tag in host.tags if tag.startswith("arch=")])
            if host
            else None,
        ]

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        if not self.rt.engine.preview_matches(ctx.job):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        found, _host, arch, runner = self.prepare(params)
        client = vulndata.client(self.rt)
        data: dict[str, Any] = {}
        for container in found.services:
            image = container.image or ""
            try:
                reference = (
                    image if pinned(image) else f"{image}@{await self.registry.digest(image)}"
                )
            except RegistryError:
                data[container.name] = {"image": image, "state": "digest_unavailable"}
                continue
            data[container.name] = await assessment(runner, reference, client)
        blocked = any(evidence.get("blocked") for evidence in data.values())
        complete = all(evidence["state"] == "covered" for evidence in data.values())
        text = (
            tr("The assessment found a critical or known exploited vulnerability.")
            if blocked
            else tr("Vulnerability data was available for the components reported by the scanner.")
            if complete
            else tr("The image assessment has gaps. Review the coverage before installing.")
        )
        lines = [str(tr("Component licenses do not establish the application's own license."))]
        for name, result in data.items():
            lines.append(f"{name} · {result['image']}")
            lines.append(str(state_label(result["state"])))
            if result.get("licenses"):
                lines.append(", ".join(result["licenses"]))
            for finding in result.get("findings", [])[:10]:
                details = [
                    finding["severity"],
                    finding["title"],
                    finding["installed"],
                    finding["fixed"],
                ]
                lines.append(" · ".join(str(part) for part in details if part))
        result = {
            "adapter": found.id,
            "adapter_revision": adapter_revision(found),
            "version": found.version,
            "architecture": arch,
            "checked_at": utcnow().isoformat(),
            "artifacts": data,
            "blocked": blocked,
            "complete": complete,
        }
        result["output"] = "\n".join(lines)
        return i18n.with_text(result, "summary", text)


def state_label(state: str) -> str:
    return {
        "covered": tr("Vulnerability data available"),
        "partial_coverage": tr("Partial vulnerability coverage"),
        "vulnerability_service_unconfigured": tr(
            "The vulnerability data service is not configured."
        ),
        "vulnerability_service_unavailable": tr(
            "The vulnerability data service could not check this image."
        ),
        "sbom_unavailable": tr("The scanner could not list the image components."),
        "digest_unavailable": tr("Could not resolve a trial image by digest."),
    }[state]
