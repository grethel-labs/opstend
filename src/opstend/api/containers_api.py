"""Proxmox containers as the runtime of applications: what a Proxmox host offers (`probe`),
the network, address range and storage OpsTend may use there, and which runtime an
application is installed with (`opstend.workloads.backends`)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException

from opstend.core.jobs import Job, JobError, Step
from opstend.i18n import tr
from opstend.proxmox import lxc_guest
from opstend.workloads import backends
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FRESH_SECONDS = 120.0  # how long what a host said about containers is believed
UNREADY_SECONDS = 5.0  # the same, while something is still missing there


async def check_host(
    rt: Runtime, host_id: str, settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Ask the host what it offers (and apply `settings` first), keep the answer."""
    doc = rt.store.get("host", host_id)
    if doc is None or not proxmox_lxc.is_proxmox(doc):
        raise HTTPException(409, tr("It is not a Proxmox VE server."))
    runner = rt.machines[host_id].runner if host_id in rt.machines else None
    if runner is None:
        raise HTTPException(409, tr("OpsTend cannot reach this host."))
    backend = proxmox_lxc.backend({})
    try:
        if settings is not None:
            await backend.configure(runner, settings)
        probe = await backend.probe(runner)
    except proxmox_lxc.LxcError as exc:
        raise HTTPException(409, str(exc)) from exc
    found = {"probe": probe, "checked_at": time.time()}
    await rt.write({"op": "put", "kind": proxmox_lxc.HOST_KIND, "id": host_id, "data": found})
    return found


async def suggest(rt: Runtime, host_id: str) -> dict[str, Any]:
    """Settings that would work on this server, for a person to confirm."""
    doc = rt.store.get("host", host_id)
    if doc is None or not proxmox_lxc.is_proxmox(doc):
        raise HTTPException(409, tr("It is not a Proxmox VE server."))
    runner = rt.machines[host_id].runner if host_id in rt.machines else None
    if runner is None:
        raise HTTPException(409, tr("OpsTend cannot reach this host."))
    try:
        return await proxmox_lxc.backend({}).suggest(runner)
    except proxmox_lxc.LxcError as exc:
        if "invalid request: action" in str(exc):  # an OpsTend there that cannot yet
            raise HTTPException(
                409, tr("Update OpsTend on this server first, then ask again.")
            ) from exc
        raise HTTPException(409, str(exc)) from exc


def setup_of(rt: Runtime, host_id: str) -> dict[str, bool] | None:
    """What a Proxmox server still lacks before applications can run in containers there,
    as far as OpsTend can help with it; None where nothing is (or it was not asked yet)."""
    doc = rt.store.get("host", host_id)
    if doc is None or not proxmox_lxc.is_proxmox(doc):
        return None
    probe = (rt.store.get(proxmox_lxc.HOST_KIND, host_id) or {}).get("probe") or {}
    if not probe:
        return None
    found = {
        "settings": probe.get("settings") is None,
        "firewall": not proxmox_lxc.firewall_enforces(probe),
    }
    return found if any(found.values()) else None


async def fresh(rt: Runtime, host_id: str) -> None:
    """Look at a Proxmox host again when the last look is old; never fails the caller."""
    doc = rt.store.get("host", host_id)
    if doc is None or not proxmox_lxc.is_proxmox(doc):
        return
    last = (rt.store.get(proxmox_lxc.HOST_KIND, host_id) or {}).get("checked_at", 0)
    # A server that still lacks something is asked again soon: a person is setting it up.
    believed = UNREADY_SECONDS if setup_of(rt, host_id) else FRESH_SECONDS
    if time.time() - float(last) < believed:
        return
    try:
        await check_host(rt, host_id)
    except HTTPException:
        return  # the runtime is then said to be unavailable, with the reason


def runtimes_for(rt: Runtime, w: Workload, host_id: str | None) -> dict[str, str]:
    """Every runtime with "" or why it is not offered for `w` on this host."""
    doc = rt.store.get("host", host_id or "") if host_id else None
    if doc is None:
        return {
            name: "" if name == backends.DEFAULT_RUNTIME else tr("Choose a host first.")
            for name in backends.RUNTIMES
        }
    return backends.offered(w, doc, rt.store, {"rt": rt})


def chosen_runtime(requested: str | None, offered: dict[str, str]) -> str:
    """The runtime to install with: the one a person chose (refused with the reason when
    it is not offered), else the container runtime where it is offered, else the host's
    default. "" stands for the default (Podman)."""
    if requested is None:
        for name in backends.RUNTIMES:
            if (
                name != backends.DEFAULT_RUNTIME
                and name not in backends.VM_RUNTIMES
                and not offered.get(name, "x")
            ):
                return name
        return ""
    if requested == backends.DEFAULT_RUNTIME:
        return ""
    if requested not in backends.RUNTIMES:
        raise HTTPException(422, tr("Unknown runtime {name}.", name=requested))
    if reason := offered.get(requested):
        raise HTTPException(409, reason)
    return requested


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
) -> None:
    @app.get("/api/hosts/{host_id}/containers")
    async def containers(host_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """What a Proxmox host last said about containers for applications."""
        doc = rt.store.get("host", host_id)
        if doc is None:
            raise HTTPException(404, tr("There is no host {host}.", host=host_id))
        found = rt.store.get(proxmox_lxc.HOST_KIND, host_id) or {}
        return {"proxmox": proxmox_lxc.is_proxmox(doc), **found}

    @app.post("/api/hosts/{host_id}/containers/check")
    async def check(host_id: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Ask a Proxmox host again what it offers for containers (programs, firewall, storage)."""
        return await check_host(rt, host_id)

    @app.post("/api/hosts/{host_id}/containers/suggest")
    async def suggestion(host_id: str, _: Any = Depends(operator)) -> dict[str, Any]:
        """Bridge, addresses and storages that would work for containers on this host.
        Nothing is changed."""
        return await suggest(rt, host_id)

    @app.post("/api/hosts/{host_id}/containers/jobs")
    async def configure_job(
        host_id: str, settings: lxc_guest.Settings, user: Any = Depends(admin)
    ) -> Any:
        """One job that sets up containers on a host that has no settings for them yet; a person
        approves it. Settings that are there are changed with PUT, never by this."""
        doc = rt.store.get("host", host_id)
        if doc is None or not proxmox_lxc.is_proxmox(doc):
            raise HTTPException(409, tr("It is not a Proxmox VE server."))
        last = (rt.store.get(proxmox_lxc.HOST_KIND, host_id) or {}).get("probe") or {}
        if last.get("settings") is not None:
            raise HTTPException(
                409,
                tr("This server already has container settings. They were left as they are."),
            )
        try:
            settings.checked()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        step = Step(
            action="containers.configure",
            params={"host": host_id, "settings": settings.model_dump(mode="json")},
        )
        job = Job(title="", category="deploy", target=f"host/{host_id}", steps=[step],
                  requested_by=user.user)  # fmt: skip
        try:
            created = await rt.engine.preview(job)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return created.model_dump(mode="json")

    @app.put("/api/hosts/{host_id}/containers")
    async def configure(
        host_id: str, settings: lxc_guest.Settings, user: Any = Depends(admin)
    ) -> dict[str, Any]:
        """Which bridge, addresses, storage and guest numbers OpsTend may use on this host."""
        try:
            settings.checked()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        found = await check_host(rt, host_id, settings.model_dump(mode="json"))
        rt.audit.record(user.user, "containers.configure", f"host/{host_id}", detail={})
        return found
