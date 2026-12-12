"""Approve and run a host-staged Grethel Labs Directory deployment."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from opstend import directory
from opstend.adapters import freeipa
from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

UNIT = "opstend-directory.service"
ACTION = "directory.setup"
TARGET = "system/directory"


def step(rt: Runtime) -> Step:
    config = rt.config.managed_directory
    if config is None or rt.demo:
        raise JobError(tr("Prepare the private Directory deployment on the controller first."))
    return Step(action=ACTION, params={
        "node": rt.config.node.id, "hostname": config.hostname, "realm": config.realm,
        "address": str(config.address), "ca_sha256": config.ca_sha256,
    })  # fmt: skip


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    if (
        rt.demo
        or rt.config.managed_directory is None
        or directory.selected(rt) != "directory"
        or directory.managed(rt)
        or rt.config.directory is not None
        or any(job.target == TARGET and job.state in TERMINAL for job in rt.engine.list())
    ):
        return []
    return [{
        "target": TARGET, "title": tr("Set up Grethel Labs Directory"),
        "reason": tr("The controller has a prepared private Grethel Labs Directory deployment"),
        "steps": [step(rt)], "key": TARGET, "ask": True,
    }]  # fmt: skip


def job(rt: Runtime, user: str) -> Job:
    return Job(title=tr("Set up Grethel Labs Directory"), category="system", target=TARGET, steps=[step(rt)],
               requested_by=user, idempotency_key=TARGET)  # fmt: skip


class Setup:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.version(directory.KIND, directory.SETTINGS)]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        if step(self.rt).params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return tr(
            "Set up and verify Grethel Labs Directory at {host} ({address}), realm {realm}, on {node}.",
            host=params["hostname"], address=params["address"], realm=params["realm"],
            node=params["node"],
        )  # fmt: skip

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        rt = self.rt
        config = rt.config.managed_directory
        if config is None or step(rt).params != params or not rt.engine.preview_matches(ctx.job):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        if (previous := directory.managed(rt)) and previous != params:
            raise JobError(
                tr("A different managed Directory is already registered for this fleet.")
            )
        version = rt.store.version(directory.KIND, directory.SETTINGS)
        try:
            config_node = rt.config.node.id
            result = await rt.runner_for(config_node).run(
                ["systemctl", "start", UNIT], check=False, timeout=1800
            )
            if result.code:
                raise freeipa.Unavailable
            ca_pem = await asyncio.to_thread(read_ca, config.ca_file)
            freeipa.authority(ca_pem, config.ca_sha256)
            async with asyncio.timeout(25):
                observed = await freeipa.FreeIPA(config, ca_pem=ca_pem).observe()
        except (OSError, ValueError, TimeoutError, httpx.HTTPError, freeipa.Unavailable) as exc:
            raise JobError(
                tr("The Directory installation did not pass its health checks.")
            ) from exc

        if rt.raft.term != ctx.job.term or rt.raft.leader_id != config_node:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        if not rt.engine.preview_matches(ctx.job):
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        connection = directory.ExternalConnection(
            hostname=config.hostname,
            address=str(config.address),
            ca_pem=ca_pem,
            ca_sha256=config.ca_sha256,
        )
        await directory.connect_managed(rt, connection, params, observed["checks"], version)
        return {"hostname": config.hostname, "realm": config.realm, "node": config_node}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return bool(
            directory.selected(self.rt) == "directory"
            and directory.managed(self.rt) == params
            and directory.overview(self.rt)["state"] == "connected"
        )

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # The pinned service state is committed only after the unit and HTTPS probe pass.
        # Its realm and recovery data are retained on the host for safe retries.
        return None


def read_ca(path: str) -> str:
    with Path(path).open(encoding="ascii") as source:
        pem = source.read(32769)
    if len(pem) > 32768:
        raise freeipa.Unavailable
    return pem
