"""What a first enabling of a Proxmox firewall leaves behind, and the job that takes it (#749).

When OpsTend no longer reaches the Proxmox API, the host's timer turns the firewall off, but
the rules and lists the job wrote stay: only the API can take them away. So before the first
write the job notes what the level held and what it is about to write (`firewall_left`).
The note goes when the job worked or took everything back. When it did neither, and Proxmox
answers again while the datacenter's firewall is off, OpsTend proposes `proxmox.firewall_cleanup`:
a person approves it, after a preview that names every entry. It takes away only what the job
wrote and nobody has changed since, and it never turns a firewall on.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core.jobs import PERSON, TERMINAL, Context, JobError, JobState
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.proxmox import firewall
from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_write import Op, apply, effective, rule_text

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.proxmox.firewall.left")
KIND = "firewall_left"
ACTION = "proxmox.firewall_cleanup"
LOOK_SECONDS = 15  # a Proxmox system that does not answer holds up no round for long


def _keys(members: list[dict[str, Any]] | None) -> set[tuple[str, bool]]:
    return {(m["cidr"], m["nomatch"]) for m in members or []}


def _names(rules: list[dict[str, Any]]) -> set[str]:
    """What these rules refer to: IP sets (`+name`), aliases, security groups."""
    used: set[str] = set()
    for rule in rules:
        if rule.get("type") == "group":
            used.add(str(rule.get("action")))
        for side in ("source", "dest"):
            value = str(rule.get(side) or "")
            if value:
                used.add(value.lstrip("+").removeprefix("dc/"))
    return used


@dataclass
class Left:
    ops: list[Op] = field(default_factory=list)
    goes: list[str] = field(default_factory=list)  # a line per entry that is taken away
    stays: list[str] = field(default_factory=list)  # ... that stays, with the reason
    # What has to stand at a position still, by the path that removes it.
    at: dict[str, dict[str, Any]] = field(default_factory=dict)


def leftover(
    place: Place,
    before: Level,
    written: Level,
    now: Level,
    others: list[dict[str, Any]] | None,
) -> Left:
    """What of the change from `before` to `written` is still in `now` and unchanged.
    `others`: the rules of every other level (they may use a set of this one); None when
    they could not be read, so nothing that a rule could use is taken away."""
    left = Left()
    base = place.base
    changed, used, there = (
        tr("changed since"),
        tr("used by a rule that stays"),
        tr("was there before"),
    )
    unsure = tr("whether another rule uses it could not be read")

    def stays(what: str, why: str) -> None:
        left.stays.append(f"{what}: {why}")

    # -- rules: only an identical one, and only as many as the job added
    rest = list(now.rules)
    mine: list[int] = []
    had = list(before.rules)
    for rule in written.rules:
        if rule in had:
            had.remove(rule)
            if rule in rest and str(rule.get("comment", "")).startswith("OpsTend"):
                stays(rule_text(rule), there)
            continue
        found = next((i for i, r in enumerate(now.rules) if r == rule and i not in mine), None)
        if found is not None:
            mine.append(found)
        elif any(
            r.get("comment") and r.get("comment") == rule.get("comment") and r not in before.rules
            for r in now.rules
        ):
            stays(rule_text(rule), changed)
    for i in sorted(mine, reverse=True):
        left.ops.append(Op("delete", f"{base}/rules/{i}"))
        left.at[f"{base}/rules/{i}"] = now.rules[i]
    left.goes += [f"#{i} {rule_text(now.rules[i])}" for i in sorted(mine)]
    rest = [r for i, r in enumerate(now.rules) if i not in mine]
    referring = None if others is None else _names([*rest, *others])

    def in_use(name: str) -> str | None:
        if referring is None:
            return unsure
        return used if name in referring else None

    # -- IP sets
    for name in sorted(written.ipsets):
        old, new, have = before.ipsets.get(name), written.ipsets[name], now.ipsets.get(name)
        if have is None or (old is not None and _keys(old) == _keys(new)):
            continue
        root = f"{base}/ipset/{name}"
        label = tr("IP set {name}", name=name)
        if old is None:
            if _keys(have) != _keys(new):
                stays(label, changed)
            elif why := in_use(name):
                stays(label, why)
            else:
                left.ops.append(Op("delete", root, {"force": "1"}))
                left.goes.append(label)
            continue
        added = _keys(new) - _keys(old)
        for cidr, nomatch in sorted(_keys(old) & _keys(have)):
            stays(f"{label}: {'!' if nomatch else ''}{cidr}", there)
        for cidr, nomatch in sorted(added & _keys(have)):
            left.ops.append(Op("delete", f"{root}/{quote(cidr, safe='')}"))
            left.goes.append(f"{label}: {'!' if nomatch else ''}{cidr}")
        # What the job took out comes back only while the set is as the job made it.
        for cidr, nomatch in sorted(_keys(old) - _keys(new)):
            if _keys(have) == _keys(new):
                left.ops.append(
                    Op("post", root, {"cidr": cidr} | ({"nomatch": "1"} if nomatch else {}))
                )
                left.goes.append(tr("{entry} comes back", entry=f"{label}: {cidr}"))
            else:
                stays(tr("{entry} stays out", entry=f"{label}: {cidr}"), changed)

    # -- aliases
    for name in sorted(written.aliases):
        old_a, new_a, have_a = (
            before.aliases.get(name),
            written.aliases[name],
            now.aliases.get(name),
        )
        if have_a is None or old_a == new_a:
            continue
        label = tr("Alias {name}", name=name)
        if have_a != new_a:
            stays(label, changed)
        elif old_a is not None:
            left.ops.append(Op("put", f"{base}/aliases/{name}", {"cidr": old_a["cidr"]}))
            left.goes.append(tr("{entry} as before", entry=label))
        elif why := in_use(name):
            stays(label, why)
        else:
            left.ops.append(Op("delete", f"{base}/aliases/{name}"))
            left.goes.append(label)

    # -- security groups: only one the job made
    for name in sorted(written.groups):
        have_g = now.groups.get(name)
        if have_g is None or before.groups.get(name) == written.groups[name]:
            continue
        label = tr("Security group {name}", name=name)
        if name in before.groups or have_g != written.groups[name]:
            stays(label, changed)
        elif why := in_use(name):
            stays(label, why)
        else:
            for i in reversed(range(len(have_g))):
                left.ops.append(Op("delete", f"{base}/groups/{name}/{i}"))
                left.at[f"{base}/groups/{name}/{i}"] = have_g[i]
            left.ops.append(Op("delete", f"{base}/groups/{name}"))
            left.goes.append(label)

    # -- options, never whether the firewall is on
    values: dict[str, str] = {}
    unset: list[str] = []
    for key in sorted((set(before.options) | set(written.options)) - {"enable"}):
        was, made, is_ = before.options.get(key), written.options.get(key), now.options.get(key)
        if was == made or is_ == was:
            continue
        label = tr("Option {name}", name=key)
        if is_ != made:
            stays(label, changed)
            continue
        left.goes.append(tr("{entry} as before", entry=label))
        if was is None:
            unset.append(key)
        else:
            values[key] = was
    if values or unset:
        data = values | ({"delete": ",".join(unset)} if unset else {})
        left.ops.append(Op("put", f"{base}/options", data))
    return left


# -- the note -------------------------------------------------------------------------------


def of(job_id: str, cluster: str, place: Place, before: Level, written: Level) -> dict[str, Any]:
    return {
        "id": job_id,
        "cluster": cluster,
        "where": asdict(place),
        "before": asdict(before),
        "written": asdict(written),
    }


async def keep(rt: Runtime, note: dict[str, Any]) -> None:
    await rt.write({"op": "put", "kind": KIND, "id": note["id"], "data": note})


async def drop(rt: Runtime, id_: str) -> None:
    """Best effort: a note that stays is found empty at the next round and goes then."""
    if rt.store.get(KIND, id_) is None:
        return
    try:
        await rt.write({"op": "delete", "kind": KIND, "id": id_})
    except Exception as exc:
        log.warning("the note of what job %s wrote could not be removed: %s", id_, exc)


async def done(rt: Runtime, id_: str, cluster: str, where: dict[str, Any]) -> None:
    """The job worked: its note goes, and those of earlier jobs on the same level."""
    for note in rt.store.list(KIND):
        if note["id"] == id_ or (note["cluster"], note["where"]) == (cluster, where):
            await drop(rt, str(note["id"]))


async def look(pve: Proxmox, note: dict[str, Any]) -> tuple[Left, bool]:
    """What is left of the note, read now, and whether the datacenter's firewall is on."""
    place = Place(**note["where"])
    options = firewall.normal_options(dict(await pve.get("/cluster/firewall/options") or {}))
    now = await firewall.read_level(pve, place)
    view = await firewall.read(pve)
    others = [
        firewall.normal_rule(r)
        for s in view.scopes
        if (s.kind, s.name) != (place.kind, place.node)
        for r in s.rules
    ]
    before, written = Level(**note["before"]), Level(**note["written"])
    left = leftover(place, before, written, now, None if view.gaps else others)
    return left, effective("cluster", options)


async def take(pve: Proxmox, left: Left) -> None:
    """Make the calls. A rule goes by its position, so what stands there is read right
    before, and Proxmox gets the digest of that reading: it refuses when anything moved."""
    for op in left.ops:
        expected = left.at.get(op.path)
        if expected is None:
            await apply(pve, [op])
            continue
        listing, pos = op.path.rsplit("/", 1)
        found = next((r for r in await pve.get(listing) or [] if int(r["pos"]) == int(pos)), None)
        if found is None or firewall.normal_rule(found) != expected:
            raise ProxmoxError(f"{listing}: {pos}")
        await pve.delete(op.path, digest=str(found.get("digest") or ""))


def _client(rt: Runtime, cluster: str) -> Proxmox:
    found = rt.proxmox_adapter(cluster)
    if not isinstance(found, Proxmox):
        raise JobError(tr("OpsTend has no connection to this Proxmox system."))
    return found


def target(cluster: str, where: dict[str, Any]) -> str:
    return f"pve:{cluster}" if where["kind"] == "cluster" else f"pve:{cluster}:node:{where['node']}"


async def survey(rt: Runtime) -> tuple[list[dict[str, Any]], set[str]]:
    """The notes there is something to offer for, and the targets that could not be read
    now (what waits for them stays as it is). Notes with nothing left go."""
    offers: list[dict[str, Any]] = []
    unknown: set[str] = set()
    for note in rt.store.list(KIND):
        job = rt.store.get("job", str(note["id"]))
        if job is not None and JobState(job["state"]) not in TERMINAL:
            continue
        if job is not None and job["state"] == JobState.SUCCEEDED:
            await drop(rt, str(note["id"]))
            continue
        where = target(note["cluster"], note["where"])
        try:
            async with asyncio.timeout(LOOK_SECONDS):
                left, on = await look(_client(rt, note["cluster"]), note)
        except (JobError, ProxmoxError, OSError, TimeoutError) as exc:
            log.info("what is left on %s could not be read: %s", where, exc)
            unknown.add(where)
            continue
        if on:  # the rules are in effect: they are a person's to change
            continue
        if not left.ops:
            await drop(rt, str(note["id"]))
            continue
        offers.append({"note": note["id"], "cluster": note["cluster"], "target": where})
    return offers, unknown


def describe(left: Left, cluster: str, place: Place) -> str:
    where = (
        tr("The Proxmox datacenter firewall of {cluster}", cluster=cluster)
        if place.kind == "cluster"
        else tr("The firewall of the Proxmox node {node}", node=place.node)
    )
    lines = [f"{where}:", tr("Taken away (written by the earlier job, unchanged since):")]
    lines += [f"  - {line}" for line in left.goes]
    if left.stays:
        lines += [tr("Stays:"), *[f"  {line}" for line in left.stays]]
    lines.append(tr("Whether the firewall is on is not changed."))
    return "\n".join(lines)


# -- the action -------------------------------------------------------------------------------


class FirewallCleanup:
    """Take away what an unfinished first enabling left behind."""

    name = ACTION
    category = "network"
    reversible = False  # nothing puts leftovers back

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        return [params, store.get(KIND, str(params["note"]))]

    async def _left(self, params: dict[str, Any]) -> tuple[dict[str, Any], Left]:
        # Without the mark the engine would take a policy's or a token's approval.
        if params.get(PERSON) is not True:
            raise JobError(tr("Only a person signed in to OpsTend can approve this change."))
        note = self.rt.store.get(KIND, str(params["note"]))
        if note is None:
            raise JobError(tr("Nothing is left of this to take away."))
        try:
            left, on = await look(_client(self.rt, note["cluster"]), note)
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr("The Proxmox firewall could not be read: {reason}", reason=str(exc)[:200])
            ) from exc
        if on:
            raise JobError(
                tr(
                    "The datacenter firewall is on now, so the rules are in effect. Change "
                    "them under Systems → Proxmox clusters."
                )
            )
        return note, left

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        note, left = await self._left(params)
        return describe(left, note["cluster"], Place(**note["where"]))

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        note, left = await self._left(params)
        step = next((s for s in ctx.job.steps if s.action == ACTION), None)
        if step is not None and step.effect:
            if describe(left, note["cluster"], Place(**note["where"])) != step.effect:
                raise JobError(tr("The firewall changed after the preview. Create a new preview."))
        try:
            await take(_client(self.rt, note["cluster"]), left)
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr(
                    "The firewall could not be cleaned up, so nothing further was removed: "
                    "{reason}",
                    reason=str(exc)[:200],
                )
            ) from exc
        return {"taken": left.goes, "kept": left.stays}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        if self.rt.store.get(KIND, str(params["note"])) is None:
            return True
        _note, left = await self._left(params)
        if left.ops:
            return False
        await drop(self.rt, str(params["note"]))
        return True

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        return None
