"""Approved jobs for checking a catalog application in a sealed environment."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from opstend import directory_resolver
from opstend.adapters.runner import Runner
from opstend.builder import trial
from opstend.core.jobs import ActionRegistry, Context, FunctionAction, JobError, Step
from opstend.core.models import Host, Model, utcnow
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.i18n import said, tr
from opstend.workloads import manager
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.models import Workload
from opstend.workloads.plan import candidates, removal_plan, reservations
from opstend.workloads.registry import Registry, RegistryError
from opstend.workloads.updates import pinned

ACTION = "adapter.trial"
KIND = "catalog_trial_cleanup"
RUN_SECONDS = 12 * 60
# A remote pull may finish after a controller lost its connection. Leave enough time
# for any pending runner operation to settle before another leader cleans up.
RECOVERY_AFTER = timedelta(minutes=30)
log = logging.getLogger("opstend.catalog_trials")


class Cleanup(Model):
    workload: Workload
    after: datetime


class CatalogTrials:
    def __init__(
        self,
        store: Store,
        adapters: Callable[[], dict[str, Adapter]],
        hosts: Callable[[], list[Host]],
        runner: Callable[[str], Runner | None],
        write: Callable[[dict[str, Any]], Awaitable[Any]],
        *,
        demo: bool = False,
    ) -> None:
        self.store = store
        self.adapters = adapters
        self.hosts = hosts
        self.runner = runner
        self.write = write
        self.demo = demo
        self.registry = Registry()
        self.active: set[str] = set()

    def register(self, actions: ActionRegistry) -> None:
        actions.register(
            FunctionAction(
                ACTION, Category.DEPLOY, describe=self.describe, execute=self.run, facts=self.facts
            )
        )

    def facts(self, params: dict[str, Any], _store: Store) -> Any:
        adapter = self.adapters().get(params["adapter"])
        host = next((h for h in self.hosts() if h.id == params["host"]), None)
        return [
            params,
            adapter.model_dump(mode="json") if adapter else None,
            (host.platform, host.address, self.architecture(host)) if host else None,
        ]

    def describe(self, params: dict[str, Any]) -> str:
        found, host, _, _ = self.prepare(params, "trial-preview")
        return tr(
            "Test {application} {version} on {host} with temporary data and an isolated network",
            application=found.name,
            version=found.version,
            host=host.name,
        )

    def step(self, adapter: str, host: str) -> Step:
        return Step(action=ACTION, params={"adapter": adapter, "host": host})

    def prepare(
        self, params: dict[str, Any], trial_id: str
    ) -> tuple[Adapter, Host, Workload, dict[str, str]]:
        if self.demo:
            raise JobError(tr("This action is only available on a real system."))
        found = self.adapters().get(params["adapter"])
        if found is None:
            raise JobError(tr("Adapter not found"))
        if (
            found.status not in (AdapterStatus.CURATED, AdapterStatus.APPROVED)
            or found.build
            or any(not service.image or service.image_id for service in found.services)
        ):
            raise JobError(tr("Choose a curated or approved adapter with published images."))
        if not found.tests:
            raise JobError(tr("This adapter has no application checks to run."))
        host = next((h for h in self.hosts() if h.id == params["host"]), None)
        if host is None or self.runner(host.id) is None:
            raise JobError(tr("Choose a reachable Linux host."))
        try:
            workload, secrets = trial.trial_workload(found, trial_id)
        except ValueError as exc:
            raise JobError(said(exc)) from exc
        # Connected dependencies, devices and external network remain absent in a trial.
        for part in workload.needs.parts if workload.needs else []:
            part.requires.reach = None
        booked = [Workload.model_validate(d) for d in self.store.list("workload")]
        records = [Cleanup.model_validate(doc) for doc in self.store.list(KIND)]
        if any(record.workload.host_id == host.id for record in records):
            raise JobError(tr("A trial on this host is still running or being cleaned up."))
        choice = candidates(workload, [host], [], reservations(booked), found.architectures)[0]
        if not choice.fits:
            raise JobError("; ".join(choice.reasons))
        workload.host_id = host.id
        return found, host, workload, secrets

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        trial_id = f"trial-{ctx.job.id}"
        found, host, workload, secrets = self.prepare(params, trial_id)
        runner = self.runner(host.id)
        if runner is None:
            raise JobError(tr("Choose a reachable Linux host."))
        if host.id in self.active:
            raise JobError(tr("A trial on this host is still running or being cleaned up."))
        self.active.add(host.id)
        try:
            try:
                for service in workload.services:
                    image = service.image
                    if image and not pinned(image):
                        service.image = f"{image}@{await self.registry.digest(image)}"
            except RegistryError as exc:
                raise JobError(tr("Could not resolve a trial image by digest.")) from exc
            record = Cleanup(workload=workload, after=utcnow() + RECOVERY_AFTER)
            await self.write(
                {"op": "put", "kind": KIND, "id": trial_id, "data": record.model_dump(mode="json")}
            )
            try:
                async with asyncio.timeout(RUN_SECONDS):
                    dns = directory_resolver.container_dns(self.store, host.id)
                    result = await trial.run(workload, secrets, runner, dns=dns)
            except TimeoutError as exc:
                # A remote operation may still be ending. Retain the cleanup record.
                raise JobError(tr("The application trial exceeded its time limit.")) from exc
            except asyncio.CancelledError:
                # The job is ended or the service stops: no new command of it starts, so
                # the trial could not be removed. It is due at once, not in half an hour.
                record.after = utcnow()
                with contextlib.suppress(Exception):
                    await asyncio.shield(
                        self.write(
                            {
                                "op": "put",
                                "kind": KIND,
                                "id": trial_id,
                                "data": record.model_dump(mode="json"),
                            }
                        )
                    )
                raise
            if not await self.clean(trial_id, record):
                raise JobError(tr("Trial cleanup is pending. OpsTend will retry it."))
        finally:
            self.active.discard(host.id)

        arch = self.architecture(host)
        checks = [
            {"name": str(check.get("name", "")), "ok": bool(check.get("ok"))}
            for check in result.checks
        ]
        passed = result.ok and len(checks) == len(workload.tests)
        status = (
            tr("Application checks passed.") if passed else tr("Application checks did not pass.")
        )
        scope = tr(
            "Start, stability and adapter checks only. Security and production connections were not checked."
        )
        images = {service.name: service.image for service in workload.services}
        return {
            "passed": passed,
            "adapter_version": found.version,
            "architecture": arch,
            "images": images,
            "checks": checks,
            "output": "\n".join(
                [status, scope, f"{found.name} {found.version} · {arch}"]
                + [f"{name}: {image}" for name, image in images.items()]
                + [f"{'✓' if check['ok'] else '✗'} {check['name']}" for check in checks]
            ),
        }

    @staticmethod
    def architecture(host: Host) -> str:
        return next((tag[5:] for tag in host.tags if tag.startswith("arch=")), "amd64")

    async def clean(self, trial_id: str, record: Cleanup) -> bool:
        runner = self.runner(record.workload.host_id or "")
        if runner is None:
            return False
        try:
            await manager.remove(record.workload, runner, purge=True)
            for cmd in removal_plan(record.workload, purge_data=True):
                argv = cmd.argv
                if argv[:1] == ["podman"]:
                    kind = "container" if argv[1] == "rm" else argv[1]
                    result = await runner.run(["podman", kind, "exists", argv[-1]], check=False)
                    if result.code != 1:
                        return False
            await self.write({"op": "delete", "kind": KIND, "id": trial_id})
        except Exception:
            log.warning("could not verify cleanup of %s", trial_id, exc_info=True)
            return False
        return True

    async def recover(self) -> None:
        for doc in self.store.list(KIND):
            record = Cleanup.model_validate(doc)
            if record.workload.host_id not in self.active and record.after <= utcnow():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(90):
                        await self.clean(record.workload.id, record)
