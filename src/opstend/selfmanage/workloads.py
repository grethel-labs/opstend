"""Watch the applications this node runs, so that self-healing can act.

Every node checks its own applications: all containers run and do not keep
restarting, and every service answers its check (HTTP or an open port) on the
container's address, or its check command, run in its container, ends well. The
results are stored as one service entry per application, written only when something
changes. After a few failed checks in a row the reconciler restarts it, within the
automation policy's budget and cooldown.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.core.models import Health, Service
from opstend.i18n import tr
from opstend.selfmanage.health import ProbeResult
from opstend.workloads import ingress, manager
from opstend.workloads.backends import Recovered, UnitState, backend_for, publishes_on_host
from opstend.workloads.models import Workload, WorkloadState
from opstend.workloads.plan import container_names

WINDOW = 5  # results kept; the reconciler looks at the last three
WATCHED = (WorkloadState.RUNNING, WorkloadState.TESTING)


@dataclass
class Container:
    running: bool
    restarts: int
    addresses: dict[str, str]  # network -> address
    health_every: str = ""  # its health check interval ("0s": never), empty without one
    recovered: Recovered | None = None  # what the node's agent started again


@dataclass
class Check:
    result: ProbeResult
    detail: str = ""
    # Forwarders whose health Podman never checks by itself (see workloads.ingress).
    unchecked: list[str] = field(default_factory=list)
    # Volumes with data of an earlier container's range (see `lost_data`).
    lost: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Units the node's agent started again after a crash: name -> exit code, when.
    recovered: dict[str, tuple[int, int]] = field(default_factory=dict)


def parse_inspect(states: dict[str, UnitState]) -> dict[str, Container]:
    """The units the backend found, as this check reads them."""
    return {
        # A start by the agent sets Podman's own counter back: both count.
        name: Container(
            u.running,
            u.restarts + (u.recovered.times if u.recovered else 0),
            dict(u.addresses),
            u.health_every,
            u.recovered,
        )
        for name, u in states.items()
    }


async def containers(w: Workload, runner: Runner) -> dict[str, Container]:
    backend = backend_for(w)
    units = backend.units(w)
    found = dict(await backend.states(runner, units))
    if not publishes_on_host(w):  # the forwarders of its ports are Podman's, on the host
        forwarders = [n for n in container_names(w) if n not in units]
        if forwarders:
            found.update(await backend_for().states(runner, forwarders))
    return parse_inspect(found)


Answers = Callable[[str, int, dict[str, Any]], Awaitable[str]]


async def answers(address: str, port: int, test: dict[str, Any]) -> str:
    """Empty when the service passes its check, otherwise what went wrong."""
    try:
        if test.get("path") == "tcp":
            _reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), 5)
            writer.close()
            return ""
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.get(f"http://{address}:{port}{test.get('path', '/')}")
    except (OSError, TimeoutError, httpx.HTTPError) as exc:
        return type(exc).__name__
    if response.status_code not in test.get("expect_status", [200]):
        return f"HTTP {response.status_code}"
    if test.get("expect_text") and test["expect_text"] not in response.text:
        return tr("the expected text is missing")
    return ""


async def check(
    w: Workload,
    runner: Runner,
    restarts_before: dict[str, int],
    probe: Answers = answers,
) -> tuple[Check, dict[str, int]]:
    """One round of checks, and the restart counters to compare the next round with."""
    found = await containers(w, runner)
    checked, restarts = await _check(w, found, restarts_before, probe, runner)
    checked.recovered = {
        n: (c.recovered.exit_code, c.recovered.at) for n, c in found.items() if c.recovered
    }
    forwarders = [ingress.container_name(w.id, p.container) for _, p in ingress.ports(w)]
    checked.unchecked = [n for n in forwarders if n in found and found[n].health_every == "0s"]
    checked.lost = await _lost_now(w, runner, failing=checked.result == ProbeResult.UNHEALTHY)
    return checked, restarts


# Data left in an earlier range does not always fail the checks (seen in the lab: the
# application reads its database and answers, but cannot write it), so every application
# is looked at: quickly every QUICK_EVERY, and every round while it fails. Measuring
# walks the volumes, so it runs in the background, at most one at a time per
# application and once per LOOK_EVERY; until it is done the data counts as lost with
# its owner unknown, and nothing is offered.
QUICK_EVERY = 600.0
LOOK_EVERY = 3600.0
_quick: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_looked: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_looking: dict[str, asyncio.Task[None]] = {}


def forget_looks(workload_id: str) -> None:
    """After the data was given back: look again from scratch."""
    _quick.pop(workload_id, None)
    _looked.pop(workload_id, None)


async def _lost_now(
    w: Workload, runner: Runner, failing: bool = False
) -> dict[str, dict[str, Any]]:
    import time

    now = time.monotonic()
    seen = _quick.get(w.id)
    if failing or seen is None or now - seen[0] >= QUICK_EVERY:
        seen = (now, await lost_data(w, runner, quick=True))
        _quick[w.id] = seen
    if not seen[1]:
        _looked.pop(w.id, None)
        return {}
    known = _looked.get(w.id)
    stale = known is None or now - known[0] >= LOOK_EVERY
    running = _looking.get(w.id)
    if stale and (running is None or running.done()):
        _looking[w.id] = asyncio.create_task(_measure(w, runner))
    return known[1] if known is not None else seen[1]


async def _measure(w: Workload, runner: Runner) -> None:
    import time

    try:
        found = await lost_data(w, runner)
    except Exception:  # the next round tries again
        return
    _looked[w.id] = (time.monotonic(), found)


async def lost_data(w: Workload, runner: Runner, quick: bool = False) -> dict[str, dict[str, Any]]:
    """Of an application that fails its checks: volumes whose data belongs to an earlier
    container's user range, so that it cannot write them (an OpsTend before #579 made
    its container again). Only a look: what to do is offered as a job."""
    import json

    from opstend.workloads.backends import DEFAULT_RUNTIME, runtime_of
    from opstend.workloads.plan import OPSTEND, owned_volumes, volume_owner_request

    if runtime_of(w) != DEFAULT_RUNTIME:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for container, volumes in owned_volumes(w).items():
        request = volume_owner_request("look", container, volumes)
        if quick:
            request = json.dumps({**json.loads(request), "quick": True})
        try:
            res = await runner.run(
                [OPSTEND, "volume-owner"], check=False, input_data=request.encode(), timeout=600
            )
        except PermissionError:  # an agent of an earlier version: it cannot look
            return {}
        if res.code != 0:
            continue
        found = json.loads(res.stdout or "{}").get("volumes") or {}
        out.update({name: v for name, v in found.items() if v.get("lost")})
    return out


async def _check(
    w: Workload,
    found: dict[str, Container],
    restarts_before: dict[str, int],
    probe: Answers,
    runner: Runner,
) -> tuple[Check, dict[str, int]]:
    restarts = {name: c.restarts for name, c in found.items()}
    missing = [n for n in container_names(w) if n not in found]
    if missing:
        text = tr("Missing containers: {names}", names=", ".join(missing))
        return Check(ProbeResult.UNHEALTHY, text), restarts
    stopped = [n for n, c in found.items() if not c.running]
    if stopped:
        text = tr("Not running: {names}", names=", ".join(stopped))
        return Check(ProbeResult.UNHEALTHY, text), restarts
    more = [n for n, c in found.items() if c.restarts > restarts_before.get(n, c.restarts)]
    made_good = {n: r for n, c in found.items() if (r := c.recovered) and not r.looping}
    looping = [n for n in more if n not in made_good]
    looping += [n for n, c in found.items() if c.recovered and c.recovered.looping]
    if looping:
        text = tr("Keeps restarting: {names}", names=", ".join(looping))
        return Check(ProbeResult.UNHEALTHY, text), restarts
    if ended := [n for n in more if n in made_good]:
        said = [
            tr(
                "{name} ended with exit code {code} and was started again.",
                name=n,
                code=made_good[n].exit_code,
            )
            for n in ended
        ]
        return Check(ProbeResult.UNHEALTHY, i18n.joined(said, " ")), restarts
    for test in w.tests:
        if test.get("service") in (None, "egress"):
            continue
        if test.get("command"):
            # Without its output: the entry is shown to everybody who sees the fleet.
            ok, problem = await manager.command_check(w, runner, test, None)
            if not ok:
                text = tr(
                    "{service} fails its check {name} ({problem})",
                    service=test["service"],
                    name=test.get("name") or "",
                    problem=problem,
                )
                return Check(ProbeResult.UNHEALTHY, text), restarts
            continue
        container = found.get(w.container(str(test["service"])))
        address = container.addresses.get(w.network_name, "") if container else ""
        if not address:
            return Check(ProbeResult.UNKNOWN, tr("The container has no address.")), restarts
        problem = await probe(address, int(test["port"]), test)
        if problem:
            text = tr(
                "{service} does not answer on port {port} ({problem})",
                service=test["service"],
                port=test["port"],
                problem=problem,
            )
            return Check(ProbeResult.UNHEALTHY, text), restarts
    return Check(ProbeResult.HEALTHY), restarts


async def runs_anyway(w: Workload, runner: Runner) -> bool:
    """Whether every container of an application stored as stopped runs: started outside
    OpsTend, or by a restart of its machine before a stop kept them down."""
    names = container_names(w)
    found = await containers(w, runner)
    return bool(names) and all(n in found and found[n].running for n in names)


def service_id(workload_id: str) -> str:
    return f"wl-{workload_id}"


def _latest(previous: dict[str, Any] | None, found: Check) -> dict[str, Any]:
    """The last crash that was made good: of this round's units or of the entry before."""
    last: dict[str, Any] = (previous or {}).get("recovered") or {}
    for name, (exit_code, at) in found.recovered.items():
        if at > last.get("at", 0):
            last = {"container": name, "exit_code": exit_code, "at": at}
    return last


def record(w: Workload, found: Check, previous: dict[str, Any] | None) -> Service:
    """The application's service entry after this round."""
    history = [*(previous or {}).get("checks", []), str(found.result)][-WINDOW:]
    health = {
        ProbeResult.HEALTHY: Health.OK,
        ProbeResult.DEGRADED: Health.WARNING,
        ProbeResult.UNKNOWN: Health.UNKNOWN,
    }.get(found.result)
    if health is None:  # failed: a single miss is a warning, three in a row critical
        recent = history[-3:]
        bad = len(recent) == 3 and all(r == ProbeResult.UNHEALTHY for r in recent)
        health = Health.CRITICAL if bad else Health.WARNING
    service = Service(
        id=service_id(w.id),
        name=w.name,
        host_id=w.host_id,
        guest_id=f"{w.host_id}:podman:{w.container(w.services[0].name)}" if w.services else None,
        health=health,
        workload_id=w.id,
        checks=history,
        detail=found.detail,
        unchecked_forwarders=found.unchecked,
        lost_data=found.lost,
        recovered=_latest(previous, found),
    )
    service.remember_texts("detail")
    return service
