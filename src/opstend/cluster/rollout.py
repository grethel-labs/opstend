"""Coordinated updates across every managed system.

One rollout updates OpsTend nodes, Proxmox hosts, Linux servers, network devices
and applications in waves that keep the fleet working:

* a canary first, then leaves before the systems they depend on
  (access points before switches before the gateway),
* never more voters offline than the quorum tolerates (counting half votes, see
  cluster.quorum),
* at most one network core device per wave and never a device together with
  something that reaches the fleet through it,
* guests are drained or migrated before their host goes down,
* every wave must pass a health gate. A failure stops the rollout and rolls
  the failed target back where the platform supports it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from pydantic import Field

from opstend.cluster.quorum import FULL, HALF
from opstend.core.models import Model, utcnow
from opstend.i18n import said, tr, trn


class TargetKind(StrEnum):
    OPSTEND = "opstend"
    PROXMOX = "proxmox"
    LINUX = "linux"
    NETWORK_GATEWAY = "network-gateway"
    NETWORK_SWITCH = "network-switch"
    NETWORK_AP = "network-ap"
    APP = "app"


NETWORK_RANK = {
    TargetKind.NETWORK_AP: 0,
    TargetKind.NETWORK_SWITCH: 1,
    TargetKind.NETWORK_GATEWAY: 2,
}


class Target(Model):
    id: str
    name: str
    kind: TargetKind
    site: str = "default"
    current: str = ""
    available: str = ""
    voter: bool = False
    depends_on: list[str] = Field(default_factory=list)  # e.g. its uplink switch
    guests: list[str] = Field(default_factory=list)
    reboot: bool = True
    criticality: int = 1  # 0 = canary material, 3 = core


class WaveState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Wave(Model):
    index: int
    targets: list[str]
    reason: str
    state: WaveState = WaveState.PENDING
    errors: dict[str, str] = Field(default_factory=dict)


class RolloutState(StrEnum):
    PLANNED = "planned"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"


class Rollout(Model):
    id: str
    title: str
    waves: list[Wave]
    state: RolloutState = RolloutState.PLANNED
    created_at: str = Field(default_factory=lambda: utcnow().isoformat())
    message: str = ""


class PlanError(ValueError):
    """Why no rollout plan could be made."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason  # safe to show: a text written here, in the reader's language


@dataclass
class Constraints:
    voters_total: int = 1
    # Targets whose voter has half a vote (see cluster.quorum); every other voter a full.
    half: set[str] = field(default_factory=set)
    max_parallel: int = 3
    canary: bool = True
    last: str | None = None  # updated alone at the end: the leading node's OpsTend


def _closure(targets: dict[str, Target]) -> dict[str, set[str]]:
    """All targets that each target reaches the fleet through (transitively)."""
    out: dict[str, set[str]] = {}

    def walk(tid: str, seen: set[str]) -> set[str]:
        for dep in targets[tid].depends_on:
            if dep in targets and dep not in seen:
                seen.add(dep)
                walk(dep, seen)
        return seen

    for tid in targets:
        out[tid] = walk(tid, set())
    return out


def _stops(target: Target) -> bool:
    """Whether the system is away for a moment while it is updated."""
    return target.reboot or target.kind == TargetKind.OPSTEND


def _last_alone(waves: list[Wave], last: str | None) -> list[Wave]:
    if not last or not any(last in w.targets for w in waves):
        return waves
    kept = [(w, [t for t in w.targets if t != last]) for w in waves]
    ordered = [Wave(index=0, targets=t, reason=w.reason) for w, t in kept if t]
    ordered.append(Wave(index=0, targets=[last], reason=tr("the leading node last")))
    return [w.model_copy(update={"index": i}) for i, w in enumerate(ordered)]


def plan(targets: list[Target], constraints: Constraints) -> list[Wave]:
    by_id = {t.id: t for t in targets}
    if len(by_id) != len(targets):
        raise PlanError(tr("Two update targets have the same id."))
    upstream = _closure(by_id)
    for tid, ups in upstream.items():
        if tid in ups:
            raise PlanError(tr("The dependencies run in a circle through {target}.", target=tid))
    downstream: dict[str, set[str]] = {t: set() for t in by_id}
    for tid, ups in upstream.items():
        for up in ups:
            downstream[up].add(tid)
    half = {t.id for t in targets if t.voter and t.id in constraints.half}
    # One voter at most has half a vote, whether or not it is updated now.
    total = FULL * constraints.voters_total - (FULL - HALF if constraints.half else 0)

    def weight(t: Target) -> int:
        return HALF if t.id in half else FULL

    def alone(t: Target) -> bool:
        """A voter that decides alone: nobody decides while it is away anyway, so it may
        go on its own, and the cluster waits for it (as with a single controller)."""
        return 2 * weight(t) > total

    quorum = constraints.voters_total // 2 + 1
    # How much voting weight may be away while the others still hold more than half.
    voter_slack = max(0, total - (total // 2 + 1))
    if any(
        t.voter and t.reboot and t.kind != TargetKind.OPSTEND
        and weight(t) > voter_slack and not alone(t)
        for t in targets
    ):  # fmt: skip
        raise PlanError(
            tr("The controllers cannot be updated without losing the majority they need.")
        )

    remaining = set(by_id)
    waves: list[Wave] = []

    def ready(tid: str) -> bool:
        # A target may go once everything that depends on it is done.
        return not (downstream[tid] & remaining - {tid})

    def order_key(tid: str) -> tuple[int, int, int, str]:
        t = by_id[tid]
        return (t.criticality, NETWORK_RANK.get(TargetKind(t.kind), -1), int(t.voter), t.name)

    if constraints.canary and len(targets) > 1:
        candidates = sorted(
            (t for t in remaining if ready(t) and not by_id[t].voter), key=order_key
        )
        if candidates:
            first = candidates[0]
            waves.append(
                Wave(index=0, targets=[first], reason=tr("canary: lowest risk target first"))
            )
            remaining.discard(first)

    while remaining:
        wave: list[str] = []
        away = 0  # voting weight away in this wave
        core_in_wave = False
        for tid in sorted((t for t in remaining if ready(t)), key=order_key):
            t = by_id[tid]
            if len(wave) >= constraints.max_parallel:
                break
            if t.voter and _stops(t):
                # OpsTend restarts in seconds: one voter at a time is safe even when
                # the others are only just enough.
                brief = t.kind == TargetKind.OPSTEND or alone(t)
                if away + weight(t) > voter_slack and not (brief and away == 0):
                    continue
            kind = TargetKind(t.kind)
            is_core = kind in (TargetKind.NETWORK_SWITCH, TargetKind.NETWORK_GATEWAY)
            if is_core and (core_in_wave or wave):
                continue
            if core_in_wave:
                break
            if any(tid in upstream[o] or o in upstream[tid] for o in wave):
                continue
            wave.append(tid)
            away += weight(t) if t.voter and _stops(t) else 0
            core_in_wave = core_in_wave or is_core
        if not wave:
            raise PlanError(tr("No target can be updated safely. Check the dependencies."))
        names = ", ".join(by_id[t].name for t in wave)
        if core_in_wave:
            reason = tr("network core alone: {names}", names=names)
        elif any(by_id[t].voter for t in wave) and half:
            reason = tr(
                "keeps more than half of the votes up (one controller has half a vote): {names}",
                names=names,
            )
        elif any(by_id[t].voter for t in wave):
            reason = trn(
                "keeps quorum ({quorum} of {total} voter up): {names}",
                "keeps quorum ({quorum} of {total} voters up): {names}",
                quorum=quorum,
                total=constraints.voters_total,
                names=names,
                by="total",
            )
        else:
            reason = tr("independent targets: {names}", names=names)
        waves.append(Wave(index=len(waves), targets=wave, reason=reason))
        remaining -= set(wave)
    return _last_alone(waves, constraints.last)


class Updater(Protocol):
    async def precheck(self, target: Target) -> None: ...
    async def drain(self, target: Target) -> None: ...
    async def apply(self, target: Target) -> None: ...
    async def healthy(self, target: Target) -> bool: ...
    async def rollback(self, target: Target) -> None: ...
    async def restore(self, target: Target) -> None: ...


@dataclass
class Runner:
    updaters: dict[str, Updater]
    on_change: Callable[[Rollout], Awaitable[None] | None] | None = None
    health_retries: int = 30
    health_interval: Callable[[], Awaitable[None]] | None = None
    log: list[str] = field(default_factory=list)

    async def _emit(self, rollout: Rollout) -> None:
        if self.on_change:
            result = self.on_change(rollout)
            if result is not None:
                await result

    async def _gate(self, updater: Updater, target: Target) -> bool:
        for _ in range(self.health_retries):
            if await updater.healthy(target):
                return True
            if self.health_interval:
                await self.health_interval()
        return False

    async def run(self, rollout: Rollout, targets: dict[str, Target]) -> Rollout:
        rollout.state = RolloutState.RUNNING
        await self._emit(rollout)
        for wave in rollout.waves:
            if wave.state == WaveState.DONE:
                continue
            wave.state = WaveState.RUNNING
            await self._emit(rollout)
            for tid in wave.targets:
                target = targets[tid]
                updater = self.updaters[TargetKind(target.kind)]
                try:
                    await updater.precheck(target)
                    await updater.drain(target)
                    await updater.apply(target)
                    if not await self._gate(updater, target):
                        raise RuntimeError("health gate failed after update")
                    await updater.restore(target)
                    self.log.append(f"{target.name}: updated to {target.available}")
                except Exception as exc:
                    wave.errors[tid] = said(exc)
                    self.log.append(f"{target.name}: failed ({exc}); rolling back")
                    try:
                        await updater.rollback(target)
                        await updater.restore(target)
                    except Exception as rb:
                        wave.errors[tid] += f"; rollback failed: {rb}"
            if wave.errors:
                wave.state = WaveState.FAILED
                rollout.state = RolloutState.PAUSED
                rollout.message = (
                    f"Wave {wave.index + 1} failed. The rollout is paused; "
                    "later waves did not start."
                )
                await self._emit(rollout)
                return rollout
            wave.state = WaveState.DONE
            await self._emit(rollout)
        rollout.state = RolloutState.DONE
        rollout.message = "All targets updated and healthy."
        await self._emit(rollout)
        return rollout
