"""Move a running workload to another host with a short interruption.

1. Prepare the target while the service keeps running: images, networks, secrets
   and containers (created, not started).
2. Copy the data volumes while the service is still running.
3. Stop the service, send only what changed, move its fixed address, start it on
   the target and run its checks there.
4. Only then remove it from the source. Its volumes stay there as a safety copy.

If anything fails, the target is cleaned up and the service runs on the source
again, as before.

No restart of either host starts a second copy: the target's containers are made without
the restart policy `always`, the source's lose it when they stop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core import inflight
from opstend.core.models import HostDevice
from opstend.i18n import said, tr
from opstend.secrets import Vault
from opstend.workloads import apply_settings, copying, manager
from opstend.workloads.backends import backend_for
from opstend.workloads.models import Workload
from opstend.workloads.plan import OPSTEND, address_request, volume_owners

log = logging.getLogger("opstend.move")

# (target node, volume, source node, export options, import options) -> result
Pull = Callable[[str, str, str, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]


# Sets the restart policy of an application's containers: with `always`, a host starts
# them when it boots, also ones only created or stopped by hand.
Policy = Callable[[Workload, Runner, list[str], str], Awaitable[None]]


class StillThere(RuntimeError):
    """The move failed, and the copy that was started on the new host may still be there:
    the old one is not started beside it."""


async def set_policy(w: Workload, runner: Runner, names: list[str], policy: str) -> None:
    for name in names:
        await backend_for(w).set_restart_policy(runner, name, policy)


@dataclass
class Side:
    host_id: str
    node_id: str
    address: str
    runner: Runner
    # The DNS servers new networks there forward to (`directory_resolver.container_dns`).
    dns: tuple[str, ...] = ()


async def _address(runner: Runner, action: str, address: str, check: bool = True) -> None:
    await runner.run(
        [OPSTEND, "service-address"],
        input_data=address_request(action, address).encode(),
        check=check,
        timeout=60,
    )


async def _running(
    runner: Runner, names: list[str], *, strict: bool = False, backend: Any = None
) -> list[str]:
    """Containers that are not running (a few seconds after the start). With `strict`,
    `backends.Unknown` when the host could not say. The runner's own timeout, as before."""
    found = await (backend or backend_for()).states(runner, names, timeout=120, strict=strict)
    return [n for n in names if not (n in found and found[n].running)]


async def move(
    current: Workload,
    moved: Workload,
    source: Side,
    target: Side,
    devices: list[HostDevice],
    peers: dict[str, Workload],
    vault: Vault,
    pull: Pull,
    settle: float = 3.0,
    reached: Callable[[str], Awaitable[None]] | None = None,  # a `comeback.Phase`
    policy: Policy = set_policy,
    left: Callable[[], None] | None = None,  # what was made on the target stayed there
) -> dict[str, Any]:
    """Move `current` (on source) to `moved` (on target). Returns what happened."""
    backend = backend_for(current)  # the source side
    there = backend_for(moved)  # the target side
    names = backend.units(current)
    volumes = volume_owners(current)
    was_running = current.state != "stopped"
    stats: dict[str, Any] = {"volumes": len(volumes), "bytes": 0, "final_bytes": 0}

    if moved.address:
        await _address(target.runner, "check", moved.address)

    begun = False  # whether anything of the new units may have been made
    started = False  # whether the new units may have run

    async def clean_target() -> None:
        # Only what this move made itself, never on the host the application is on.
        if begun and target.host_id != source.host_id:
            await there.remove(moved, target.runner, purge=True)

    async def drop_target() -> None:
        """Before anything was stopped: a target that does not answer keeps what it has,
        and what ended the move is told."""
        try:
            await clean_target()
        except Exception:
            log.warning("removing %s from the new host failed", current.id, exc_info=True)
            if left is not None:
                left()

    try:
        # Without `always` until they are started: a restart of that host while the
        # data is copied must not start them.
        plan = there.create_plan(
            moved,
            moved.bind(target.address),
            devices,
            peers,
            start=False,
            restart="no",
            dns=target.dns,
        )
        if reached is not None:
            await reached("down")
        begun = True
        await there.execute(plan, target.runner, vault)
        # Load the check image now, not while the service is stopped.
        await there.fetch_probe(target.runner)
        source_maps = {v: await backend.id_map(source.runner, c) for v, c in volumes.items()}
        target_maps = {v: await there.id_map(target.runner, c) for v, c in volumes.items()}
        passes: dict[str, dict[str, Any]] = {}
        for volume in volumes:
            with copying.patiently():  # the service still runs on the old host
                result = await pull(
                    target.node_id,
                    volume,
                    source.node_id,
                    {"idmap": source_maps[volume]},
                    {"idmap": target_maps[volume]},
                )
            passes[volume] = result["manifest"]
            stats["bytes"] += result["bytes"]
    except BaseException:
        await inflight.to_the_end(drop_target())
        raise

    stopped_at = time.monotonic()
    try:
        if was_running:
            # Entry points first, so nothing new arrives while the services stop.
            for name in reversed(names):
                await backend.stop(source.runner, [name], grace=30, timeout=90, check=True)
            await policy(current, source.runner, names, "no")
        # A service that is slow to stop usually keeps answering until it does.
        halted_at = time.monotonic()
        stats["stop_s"] = round(halted_at - stopped_at, 1)
        with copying.stopped():
            for volume in volumes:
                result = await pull(
                    target.node_id,
                    volume,
                    source.node_id,
                    {"idmap": source_maps[volume], "previous": passes[volume]},
                    {"idmap": target_maps[volume]},
                )
                stats["final_bytes"] += result["bytes"]
        if current.address:
            await _address(source.runner, "remove", current.address)
        if moved.address:
            await _address(target.runner, "add", moved.address)
        if was_running:
            if reached is not None:
                await reached("ran")
            started = True
            # Before the start: an older Podman makes the containers again for this.
            await policy(moved, target.runner, names, "always")
            await there.start_all(target.runner, names, moved.network_name)
            await asyncio.sleep(settle)
            down = await _running(target.runner, names)
            if down:
                raise RuntimeError(
                    tr("These containers do not run on the target: {names}", names=", ".join(down))
                )
            moved.tests = await manager.smoke_tests(moved, target.runner, vault=vault)
            failed = [t for t in moved.tests if not t["ok"]]
            if failed:
                raise RuntimeError(manager.checks_failed(failed))
            await manager.verify_ingress(moved, target.runner, moved.bind(target.address))
            await apply_settings.apply_all(moved, target.runner, vault)
            stats["restart_s"] = round(time.monotonic() - halted_at, 1)
    except BaseException as exc:
        log.warning("move of %s failed, going back: %s", current.id, exc)

        async def way_back() -> None:
            try:
                await clean_target()
                if started and await there.states(target.runner, names, timeout=60, strict=True):
                    raise StillThere(tr("The copy on the new host could not be removed."))
            except Exception as inner:  # the old host must get its service back
                log.warning("removing %s from the new host failed: %s", current.id, inner)
                if not started and left is not None:
                    left()
                if started:
                    raise StillThere(
                        tr(
                            "The move failed, and the copy on the new host could not be "
                            "removed, so the old one was not started beside it."
                        )
                    ) from inner
            if current.address:
                await _address(source.runner, "add", current.address, check=False)
            if was_running:
                await policy(current, source.runner, names, "always")
                await backend.start_all(source.runner, names, current.network_name, check=False)

        await inflight.to_the_end(way_back())
        if isinstance(exc, asyncio.CancelledError):
            raise  # the job was ended: it says so
        if was_running:
            try:  # the start above says nothing: look whether it runs
                await asyncio.sleep(settle)
                down = await _running(source.runner, names, backend=backend)
            except Exception as inner:
                down = names
                log.warning("whether %s runs again is not known: %s", current.id, inner)
            if down:
                raise RuntimeError(
                    tr(
                        "The move failed, and the service was not seen running on the old "
                        "host ({names}). Start it on its page; its log says why if it does "
                        "not come up. The move failed because: {error}",
                        names=", ".join(down),
                        error=said(exc, 300),
                    )
                ) from exc
        raise RuntimeError(
            tr(
                "The move failed and the service runs on the old host again: {error}",
                error=said(exc, 300),
            )
        ) from exc

    if reached is not None:  # the target has proven itself: no way back from here
        await reached("started")
    # The old containers go; the data stays there until somebody deletes it.
    await inflight.past_return(backend.remove(current, source.runner, purge=False))
    return stats
