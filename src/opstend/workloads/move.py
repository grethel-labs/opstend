"""Move a running workload to another host with a short interruption.

1. Prepare the target while the service keeps running: images, networks, secrets
   and containers (created, not started).
2. Copy the data volumes while the service is still running.
3. Stop the service, send only what changed, move its fixed address, start it on
   the target and run its checks there.
4. Only then remove it from the source. Its volumes stay there as a safety copy.

If anything fails, the target is cleaned up and the service runs on the source
again, as before.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opstend.adapters.runner import Runner
from opstend.core.models import HostDevice
from opstend.i18n import tr
from opstend.secrets import Vault
from opstend.workloads import manager
from opstend.workloads.models import Workload
from opstend.workloads.plan import (
    OPSTEND,
    address_request,
    container_names,
    podman_plan,
    volume_owners,
)
from opstend.workloads.transfer import parse_idmap

log = logging.getLogger("opstend.move")

# (target node, volume, source node, export options, import options) -> result
Pull = Callable[[str, str, str, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class Side:
    host_id: str
    node_id: str
    address: str
    runner: Runner
    # The DNS servers new networks there forward to (`directory_resolver.container_dns`).
    dns: tuple[str, ...] = ()


async def _idmap(runner: Runner, container: str) -> list[str]:
    result = await runner.run(
        ["podman", "inspect", "--format", "{{json .HostConfig.IDMappings}}", container]
    )
    data = json.loads(result.stdout or "null") or {}
    entries = [str(x) for x in data.get("UidMap") or []]
    parse_idmap(entries)  # validate
    return entries


async def _address(runner: Runner, action: str, address: str, check: bool = True) -> None:
    await runner.run(
        [OPSTEND, "service-address"],
        input_data=address_request(action, address).encode(),
        check=check,
        timeout=60,
    )


async def _running(runner: Runner, names: list[str]) -> list[str]:
    """Containers that are not running (a few seconds after the start)."""
    result = await runner.run(
        ["podman", "inspect", "--format", "{{.Name}} {{.State.Running}}", *names], check=False
    )
    up = {line.split()[0] for line in result.stdout.splitlines() if line.endswith(" true")}
    return [n for n in names if n not in up]


PROXY_PATIENCE = 60  # looks, a second apart, until a started outbound proxy answers


async def start_all(
    runner: Runner, names: list[str], network: str = "", check: bool = True
) -> None:
    """Start an application's containers in order. Its outbound proxy comes first, and the
    others only once it answers (or after `PROXY_PATIENCE` looks): software that downloads
    at its start would otherwise find no way out yet and stop.
    """
    proxy = [n for n in names if n.endswith("-egress")]
    for name in proxy:
        await runner.run(["podman", "start", name], check=check, timeout=300)
    if proxy and network:
        for _ in range(PROXY_PATIENCE):
            found = await runner.run(
                ["podman", "run", "--rm", "--network", network, "--cap-drop=ALL",
                 manager.PROBE_IMAGE, "-sS", "--max-time", "5", "-o", "/dev/null",
                 "telnet://egress:3128"],
                check=False,
                timeout=60,
            )  # fmt: skip
            if found.code in (0, 28, 49):  # connected; the telnet scheme ends with a timeout
                break
            await asyncio.sleep(1)
    for name in names:
        if name not in proxy:
            await runner.run(["podman", "start", name], check=check, timeout=300)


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
) -> dict[str, Any]:
    """Move `current` (on source) to `moved` (on target). Returns what happened."""
    names = container_names(current)
    volumes = volume_owners(current)
    was_running = current.state != "stopped"
    stats: dict[str, Any] = {"volumes": len(volumes), "bytes": 0, "final_bytes": 0}

    if moved.address:
        await _address(target.runner, "check", moved.address)

    async def clean_target() -> None:
        await manager.remove(moved, target.runner, purge=True)

    try:
        # A stopped application stays stopped there, also when that host restarts.
        policy = "always" if was_running else "no"
        plan = podman_plan(
            moved,
            moved.bind(target.address),
            devices,
            peers,
            start=False,
            restart=policy,
            dns=target.dns,
        )
        await manager.execute(plan, target.runner, vault)
        # Load the check image now, not while the service is stopped.
        await target.runner.run(
            ["podman", "pull", "--quiet", manager.PROBE_IMAGE], check=False, timeout=600
        )
        source_maps = {v: await _idmap(source.runner, c) for v, c in volumes.items()}
        target_maps = {v: await _idmap(target.runner, c) for v, c in volumes.items()}
        passes: dict[str, dict[str, Any]] = {}
        for volume in volumes:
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
        await clean_target()
        raise

    stopped_at = time.monotonic()
    try:
        if was_running:
            # Entry points first, so nothing new arrives while the services stop.
            for name in reversed(names):
                await source.runner.run(["podman", "stop", "--time", "30", name], timeout=90)
        # A service that is slow to stop usually keeps answering until it does.
        halted_at = time.monotonic()
        stats["stop_s"] = round(halted_at - stopped_at, 1)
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
            await start_all(target.runner, names, moved.network_name)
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
            stats["restart_s"] = round(time.monotonic() - halted_at, 1)
    except BaseException as exc:
        log.warning("move of %s failed, going back: %s", current.id, exc)
        await clean_target()
        if current.address:
            await _address(source.runner, "add", current.address, check=False)
        if was_running:
            await start_all(source.runner, names, current.network_name, check=False)
        raise RuntimeError(
            tr(
                "The move failed and the service runs on the old host again: {error}",
                error=str(exc)[:300],
            )
        ) from exc

    # The old containers go; the data stays there until somebody deletes it.
    await manager.remove(current, source.runner, purge=False)
    return stats
