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
import time
from dataclasses import asdict, dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core.jobs import PERSON, TERMINAL, Context, JobError, JobState
from opstend.core.store import Store
from opstend.i18n import as_said, said, tr
from opstend.proxmox import firewall, firewall_named
from opstend.proxmox.firewall import Level, Place
from opstend.proxmox.firewall_write import Op, apply, effective, rule_text

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.proxmox.firewall.left")
KIND = "firewall_left"
ACTION = "proxmox.firewall_cleanup"
KEY = "firewall-left:"  # the idempotency key of a proposal: this and the note's id
# A note is read at once when its job ended, then every few minutes; after a read that
# failed, ever further apart. All notes of a round share one time budget.
LOOK_EVERY = 300.0
LOOK_AT_MOST = 1800.0
ROUND_SECONDS = 15.0


def _entry(label: str, cidr: str, nomatch: bool = False) -> str:
    """One entry of an IP set, as the preview names it."""
    return tr("{label}: {entry}", label=label, entry=f"{'!' if nomatch else ''}{cidr}")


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
            stays(_entry(label, cidr, nomatch), there)
        for cidr, nomatch in sorted(added & _keys(have)):
            left.ops.append(Op("delete", f"{root}/{quote(cidr, safe='')}"))
            left.goes.append(_entry(label, cidr, nomatch))
        # What the job took out comes back only while the set is as the job made it.
        for cidr, nomatch in sorted(_keys(old) - _keys(new)):
            if _keys(have) == _keys(new):
                left.ops.append(
                    Op("post", root, {"cidr": cidr} | ({"nomatch": "1"} if nomatch else {}))
                )
                left.goes.append(tr("{entry} comes back", entry=_entry(label, cidr)))
            else:
                stays(tr("{entry} stays out", entry=_entry(label, cidr)), changed)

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


@dataclass
class Looked:
    """What the last look at a note found, and when the next one is due."""

    due: float = 0.0
    seen: bool = False
    offer: bool = False
    unknown: bool = False
    failures: int = 0


def describe(left: Left, cluster: str, place: Place) -> str:
    where = (
        tr("The Proxmox datacenter firewall of {cluster}", cluster=cluster)
        if place.kind == "cluster"
        else tr("The firewall of the Proxmox node {node}", node=place.node)
    )
    lines = [
        tr("{label}:", label=where),
        tr("Taken away (written by the earlier job, unchanged since):"),
    ]
    lines += [tr("  - {line}", line=line) for line in left.goes]
    if left.stays:
        lines += [tr("Stays:"), *[tr("  {line}", line=line) for line in left.stays]]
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
        self.clock = time.monotonic
        self.looked: dict[str, Looked] = {}
        self.named = firewall_named.Keeper(rt)

    async def survey(self) -> tuple[list[dict[str, Any]], set[str]]:
        """The notes there is something to offer for, and the targets that could not be
        read (what waits for them stays as it is). Between two looks at a note, what the
        last one found holds. Notes with nothing left, and declined ones, go. The same
        look drops what is kept about networks somebody took out (`firewall_named`)."""
        await self.named.sweep()
        notes = await self._open_notes()
        self.looked = {str(n["id"]): self.looked.get(str(n["id"]), Looked()) for n in notes}
        # The longest due first, so that one that hangs cannot starve the others.
        notes.sort(key=lambda n: self.looked[str(n["id"])].due)
        loop = asyncio.get_running_loop()
        until, first = loop.time() + ROUND_SECONDS, True
        offers: list[dict[str, Any]] = []
        unknown: set[str] = set()
        for note in notes:
            id_ = str(note["id"])
            known = self.looked[id_]
            where = target(note["cluster"], note["where"])
            if known.due <= self.clock() and loop.time() < until:
                gone = await self._look(note, known, until, first)
                first = False
                if gone:
                    continue
            if known.offer:
                offers.append({"note": id_, "cluster": note["cluster"], "target": where})
            if known.unknown or not known.seen:
                unknown.add(where)
        return offers, unknown

    async def _open_notes(self) -> list[dict[str, Any]]:
        """The notes of jobs that ended and left something that was not declined."""
        notes = self.rt.store.list(KIND)
        if not notes:
            return []
        declined = {
            str(j.get("idempotency_key"))
            for j in self.rt.store.list("job")
            if j.get("state") == JobState.REJECTED
        }
        found = []
        for note in notes:
            id_ = str(note["id"])
            job = self.rt.store.get("job", id_)
            if job is not None and JobState(job["state"]) not in TERMINAL:
                continue
            if KEY + id_ in declined or (job is not None and job["state"] == JobState.SUCCEEDED):
                await drop(self.rt, id_)
                continue
            found.append(note)
        return found

    async def _look(self, note: dict[str, Any], known: Looked, until: float, first: bool) -> bool:
        """Read one note's level into `known`. True when nothing is left and it went."""
        try:
            async with asyncio.timeout_at(until):
                left, on = await look(_client(self.rt, note["cluster"]), note)
        except (JobError, ProxmoxError, OSError, TimeoutError) as exc:
            log.info("what job %s left could not be read: %s", note["id"], exc)
            known.seen, known.offer, known.unknown = True, False, True
            # Cut short because others used the round's time: due again at once.
            if first or not isinstance(exc, TimeoutError):
                known.failures += 1
                wait = min(LOOK_EVERY * 2 ** (known.failures - 1), LOOK_AT_MOST)
                known.due = self.clock() + wait
            return False
        if not on and not left.ops:
            await drop(self.rt, str(note["id"]))
            return True
        # With the firewall on the rules are in effect: they are a person's to change.
        known.seen, known.offer, known.unknown = True, not on, False
        known.failures, known.due = 0, self.clock() + LOOK_EVERY
        return False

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
                tr("The Proxmox firewall could not be read: {reason}", reason=said(exc, 200))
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
        step = next((s for s in ctx.job.steps if s.action == ACTION), None)
        if step is not None and step.effect:
            found = await as_said(
                step.effect,
                partial(self._left, params),
                lambda f: describe(f[1], f[0]["cluster"], Place(**f[0]["where"])),
            )
            if found is None:
                raise JobError(tr("The firewall changed after the preview. Create a new preview."))
            note, left = found
        else:
            note, left = await self._left(params)
        try:
            await take(_client(self.rt, note["cluster"]), left)
        except (ProxmoxError, OSError) as exc:
            raise JobError(
                tr(
                    "The firewall could not be cleaned up, so nothing further was removed: "
                    "{reason}",
                    reason=said(exc, 200),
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
