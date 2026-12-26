"""Island mode: a node cut off from every leader looks after its own machine.

A node that has heard from no leader with a majority for as long as the cluster takes
to call a node *down* (`DOWN_AFTER`) becomes an island: a controller for its own
machine and nothing else. It may do only what the automation policy, as it was last
replicated to this node, lets OpsTend do without asking:

* restart an application of this machine after the same three failed checks as the
  cluster, and deploy it again from its stored definition if parts are missing,
* rebuild the firewall around the applications (`opstend isolate`),
* if the policy says so, back up its applications to this same machine.

Budget, cooldown and kill switch are the policy's; they are counted here, on top of
the automatic jobs the cluster ran before the link broke. With the kill switch on,
nothing changes. An island never writes the cluster's data, never touches another
machine, never starts an application that belongs to another host, and changes no
members, roles, secrets, accounts, networks or adapters. It asks the agent for nothing
the agent did not already do for the cluster.

Everything it did goes into a journal on disk (bounded, kept across restarts). As
soon as a leader is heard again the node is no island any more - `active` looks at
the consensus each time it is asked, so nothing new from the leader is acted on while
the island still acts. The journal then goes to the leader, which records it in the
cluster's history (`record`), and is cleared. An application the cluster started
elsewhere meanwhile is stopped by the usual rule (`workloads.fence`); the fence waits
for an island action that is still under way (`lock`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opstend import directory_resolver, i18n
from opstend.adapters.runner import Runner
from opstend.core.jobs import JobState
from opstend.core.models import DOWN_AFTER
from opstend.core.policy import Autonomy, Category, Governor, Policy, Verdict
from opstend.i18n import said, tr, trn
from opstend.selfmanage import workloads as app_health
from opstend.selfmanage.health import ProbeResult
from opstend.workloads.models import Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.island")

FILE = "island.json"
CHECK_EVERY = 30.0  # seconds, as the cluster's own checks (Runtime._watch_workloads)
TICK = 5.0  # how often the island looks whether it still is one
FAILURES = 3  # failed checks in a row before a repair, as the reconciler
MAX_ENTRIES = 200  # journal entries kept on disk; older ones are counted as dropped
MAX_DETAIL = 500
KEEP_BACKUPS = 2  # copies per application made while cut off
BACKUP_PREFIX = "island"  # backup ids made while cut off start with it


class Kind(StrEnum):
    ENTERED = "entered"
    LEFT = "left"
    CHECK_FAILED = "check_failed"
    RESTART = "restart"
    REDEPLOY = "redeploy"
    REFUSED = "refused"
    BACKUP = "backup"
    FIREWALL = "firewall"


# Why an island did not do something. Stored as a code, rendered on reading.
REASONS = (
    "kill_switch",
    "budget",
    "cooldown",
    "approval",
    "observe",
    "unknown_policy",
    "off",
    "job",
)
ACTIONS = ("restart", "backup", "firewall")


class IslandError(ValueError):
    """What a person asked for is not possible on this island; the text says why."""


def reason_text(code: str) -> str:
    return {
        "kill_switch": tr("The kill switch is on."),
        "budget": tr("Retry budget used up; needs you."),
        "cooldown": tr("Cooldown active; needs you."),
        "approval": tr("Your automation rules want a person to approve this."),
        "observe": tr("Your automation rules only report this."),
        "unknown_policy": tr("The automation rules are not known on this machine."),
        "off": tr("Backups while cut off are turned off in your automation rules."),
        "job": tr(
            "A job of the cluster was working on it when the link was lost; it stays as that job left it."
        ),
    }.get(code, tr("Policy: needs approval."))


def describe(entry: dict[str, Any]) -> str:
    """One journal entry in plain words (translatable as a whole)."""
    name = str(entry.get("name") or entry.get("workload") or "")
    ok = entry.get("ok", True) is not False
    detail = str(entry.get("detail") or "")
    kind = entry.get("kind")
    if kind == Kind.ENTERED:
        return tr("Cut off from the cluster. OpsTend acts only for this machine.")
    if kind == Kind.LEFT:
        return tr("Reached the cluster again.")
    if kind == Kind.CHECK_FAILED:
        count = int(entry.get("count") or 1)
        return trn(
            "{name} failed its check: {detail}",
            "{name} failed its check {count} times in a row: {detail}",
            name=name,
            count=count,
            detail=detail,
        )
    if kind == Kind.RESTART:
        if ok:
            return tr("Restarted {name}.", name=name)
        return tr("Could not restart {name}: {detail}", name=name, detail=detail)
    if kind == Kind.REDEPLOY:
        if ok:
            return tr("Deployed {name} again from its stored definition.", name=name)
        return tr("Could not deploy {name} again: {detail}", name=name, detail=detail)
    if kind == Kind.BACKUP:
        if ok:
            return tr("Backed up {name} to this machine.", name=name)
        return tr("Could not back up {name}: {detail}", name=name, detail=detail)
    if kind == Kind.FIREWALL:
        if ok:
            return tr("Rebuilt the firewall around the applications.")
        return tr("Could not rebuild the firewall around the applications: {detail}", detail=detail)
    reason = reason_text(str(entry.get("reason", "")))
    action = entry.get("action")
    if action == "backup":
        return tr("Did not back up {name}. {reason}", name=name, reason=reason)
    if action == "firewall":
        return tr("Did not rebuild the firewall. {reason}", reason=reason)
    return tr("Did not restart {name}. {reason}", name=name, reason=reason)


# --- the journal on disk ------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


class Journal:
    """What the island did, kept in one file of the node's data directory (mode 0600).

    Written whole and moved into place, so a crash leaves the old or the new file. The
    `epoch` names this journal; with the sequence numbers of its entries the leader
    records each entry once, however often it is sent.
    """

    def __init__(self, path: Path | None, now: Callable[[], datetime] = _now) -> None:
        self.path = path
        self.now = now
        self.data = self._load()

    @staticmethod
    def _fresh() -> dict[str, Any]:
        return {
            "version": 1,
            "epoch": secrets.token_hex(8),
            "next": 1,
            "since": None,  # when this node was cut off; None while connected
            "state_from": None,  # when it last heard a leader: how old its data is
            "until": None,  # when it heard a leader again
            "entries": [],
            "dropped": 0,  # entries that did not fit
            "spent": {},  # budget key -> times of automatic actions (never sent)
            "backups": [],  # copies made while cut off that are still on this machine
            "codes": {},  # user -> second-factor time step used while cut off
        }

    def _load(self) -> dict[str, Any]:
        fresh = self._fresh()
        if self.path is None or not self.path.exists():
            return fresh
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError) as exc:
            log.warning("the island journal cannot be read, starting a new one: %s", exc)
            return fresh
        if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
            return fresh
        return {**fresh, **data}

    def save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        made = self.path.with_name(f".{self.path.name}.new")
        fd = os.open(made, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(self.data, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(made, self.path)

    @property
    def entries(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = self.data["entries"]
        return found

    def add(self, kind: Kind, **fields: Any) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "seq": int(self.data["next"]),
            "at": self.now().isoformat(),
            "kind": str(kind),
            **{k: v for k, v in fields.items() if v not in (None, "")},
        }
        if "detail" in entry:
            entry["detail"] = str(entry["detail"])[:MAX_DETAIL]
        self.data["next"] = entry["seq"] + 1
        self.entries.append(entry)
        if len(self.entries) > MAX_ENTRIES:
            self.data["dropped"] = int(self.data["dropped"]) + len(self.entries) - MAX_ENTRIES
            del self.entries[: len(self.entries) - MAX_ENTRIES]
        self.save()
        return entry

    def again(self, entry: dict[str, Any], **fields: Any) -> None:
        """The same thing happened again: count it in the entry instead of adding one."""
        entry.update(fields, count=int(entry.get("count") or 1) + 1, last=self.now().isoformat())
        if "detail" in entry:
            entry["detail"] = str(entry["detail"])[:MAX_DETAIL]
        self.save()

    def pending(self, entry: dict[str, Any] | None) -> bool:
        return entry is not None and any(e is entry for e in self.entries)

    def begin(self, state_from: datetime, since: datetime | None = None) -> None:
        self.data.update(
            since=(since or self.now()).isoformat(), state_from=state_from.isoformat(), until=None
        )
        self.add(Kind.ENTERED)

    def end(self) -> None:
        self.data["until"] = self.now().isoformat()
        self.add(Kind.LEFT)

    def handed_back(self, upto: int, backups: set[str] | None = None) -> None:
        """The leader has everything up to `upto`, and recorded these backups: from now
        on they are the cluster's, listed and kept like its own.
        """
        self.data["entries"] = [e for e in self.entries if int(e["seq"]) > upto]
        if backups:
            self.data["backups"] = [b for b in self.data["backups"] if b["id"] not in backups]
        self.data["dropped"] = 0
        self.data["codes"] = {}
        if not self.entries and self.data.get("until"):
            self.data.update(since=None, state_from=None, until=None)
        self.save()

    def spent(self, key: str, within: timedelta) -> list[datetime]:
        now = self.now()
        times = [datetime.fromisoformat(t) for t in self.data["spent"].get(key, [])]
        return [t for t in times if now - t <= within]

    def spend(self, key: str, within: timedelta) -> None:
        kept = [*self.spent(key, within), self.now()]
        self.data["spent"][key] = [t.isoformat() for t in kept]
        self.save()


# --- the island ---------------------------------------------------------------------

Check = Callable[
    [Workload, Runner, dict[str, int]], Awaitable[tuple[app_health.Check, dict[str, int]]]
]


@dataclass
class Host:
    """What an island needs from its node. The runtime fills it in (`for_runtime`)."""

    silent_for: Callable[[], float]  # seconds since a leader with a majority was heard
    enabled: Callable[[], bool]  # island mode applies on this node at all
    policy: Callable[[], Policy | None]  # as last replicated; None when not known here
    workloads: Callable[[], list[Workload]]  # running on this node's own machine
    runner: Callable[[str], Runner]  # the agent of one of this node's machines
    repair: Callable[[str], Awaitable[bool]]  # restart or deploy again; True: deployed
    firewall: Callable[[], Awaitable[tuple[bool, str]]]
    send: Callable[[dict[str, Any]], Awaitable[None]]  # to the leader; raises if not now
    leader_known: Callable[[], bool]
    # A leader's own message arrived since this process started. A start is no such word:
    # a node that was cut off before it restarted stays an island until one arrives.
    leader_heard: Callable[[], bool]
    backup: Callable[[Workload, str], Awaitable[dict[str, Any]]] | None = None
    # Removes one of the island's own backups: its id, and how it was stored.
    forget_backup: Callable[[Workload, str, str], Awaitable[None]] | None = None
    backup_records: Callable[[str], list[dict[str, Any]]] = lambda _w: []
    # Automatic jobs the cluster ran: (category, target) -> when, for the budget.
    recent_jobs: Callable[[str, str], list[datetime]] = lambda _c, _t: []
    check: Check = app_health.check
    # A job of the cluster that was under way works on this application (a host update
    # stops them before its snapshot): the island leaves it as that job left it.
    held: Callable[[str], bool] = lambda _w: False


@dataclass
class Island:
    host: Host
    journal: Journal
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    _probes: dict[str, list[ProbeResult]] = field(default_factory=dict)
    _restarts: dict[str, dict[str, int]] = field(default_factory=dict)
    _streaks: dict[str, dict[str, Any]] = field(default_factory=dict)  # failed checks
    _refusals: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    _seen: bool = False  # this process acted as an island already
    _next_check: float = 0.0

    # -- state -----------------------------------------------------------------------

    @property
    def active(self) -> bool:
        """Whether this node is an island right now. Asked anew each time: the moment a
        leader is heard, it is not.
        """
        try:
            return self.host.enabled() and self.host.silent_for() > DOWN_AFTER.total_seconds()
        except Exception:  # an island only when that is certain
            return False

    @property
    def continued(self) -> bool:
        """This node was cut off when it stopped, and no leader has been heard since it
        started again: the same island goes on. It acts again only once `active` says so
        (the same wait as at any start).
        """
        data = self.journal.data
        try:
            return (
                bool(data.get("since"))
                and not data.get("until")
                and self.host.enabled()
                and not self.host.leader_heard()
            )
        except Exception:
            return False

    @property
    def cut_off(self) -> bool:
        """What the web app and sign-in go by: acting as an island, or one that goes on
        after a restart and waits before it acts.
        """
        return self.active or self.continued

    def times(self) -> tuple[str | None, str | None]:
        """Since when this node is cut off, and from when its data is. Whoever notices
        first, a page or the next round, writes them down, so they never change.
        """
        if self.cut_off:
            self._begin()
        data = self.journal.data
        if data.get("since") and not data.get("until"):
            return data["since"], data.get("state_from")
        return None, None

    def _begin(self) -> None:
        """Write the start of the island down, once: when the leader was last heard,
        and that time plus how long it takes to call a node down.
        """
        data = self.journal.data
        if data.get("since") and not data.get("until"):
            return
        heard = _now() - timedelta(seconds=self.host.silent_for())
        self.journal.begin(heard, heard + DOWN_AFTER)
        log.warning("no leader heard for %s: acting for this machine only", DOWN_AFTER)

    def status(self) -> dict[str, Any]:
        data = self.journal.data
        cut_off = self.cut_off
        policy = self.host.policy() if cut_off else None
        since, state_from = self.times()
        return {
            "active": cut_off,
            "since": since if cut_off else data.get("since"),
            "state_from": state_from if cut_off else data.get("state_from"),
            "until": data.get("until"),
            "waiting": len(self.journal.entries),
            "rules_known": policy is not None or not cut_off,
            "kill_switch": bool(policy and policy.kill_switch),
            "restarts": bool(policy and policy.autonomy.get(Category.RESTART) == Autonomy.AUTO),
            "backups": bool(policy and policy.island_backups),
        }

    # -- the loop --------------------------------------------------------------------

    async def run(self) -> None:
        i18n.current.set(i18n.DEFAULT)  # stored texts are rendered on reading
        while True:
            try:
                await self.tick()
            except Exception:
                log.exception("island round failed")
            await asyncio.sleep(TICK)

    async def tick(self, clock: float | None = None) -> None:
        clock = asyncio.get_running_loop().time() if clock is None else clock
        if not self.active:
            self._seen = False
            if self.continued:
                return  # restarted while cut off: the island goes on, it waits to act
            if self.journal.data.get("since") and not self.journal.data.get("until"):
                self.journal.end()
                log.info("a leader is heard again: this node is no island any more")
            if self.journal.entries and self.host.leader_known():
                await self.hand_back()
            return
        if not self._seen:
            self._seen = True
            self._probes.clear()
            self._streaks.clear()
            self._refusals.clear()
            self._next_check = clock
            self._begin()
            await self._firewall(self.host.policy(), "")
        if clock >= self._next_check:
            self._next_check = clock + CHECK_EVERY
            await self.check_round()

    async def check_round(self) -> None:
        policy = self.host.policy()
        for w in self.host.workloads():
            if not self.active:
                return
            try:
                found, counts = await self.host.check(
                    w, self.host.runner(w.host_id or ""), self._restarts.get(w.id, {})
                )
            except Exception as exc:  # the next round tries again
                log.warning("checking %s failed: %s", w.id, exc)
                continue
            self._restarts[w.id] = counts
            history = [*self._probes.get(w.id, []), found.result][-app_health.WINDOW :]
            self._probes[w.id] = history
            if found.result == ProbeResult.UNHEALTHY:
                self._failed(w, found.detail)
            elif found.result == ProbeResult.HEALTHY:
                self._streaks.pop(w.id, None)
            recent = history[-FAILURES:]
            if len(recent) == FAILURES and all(r == ProbeResult.UNHEALTHY for r in recent):
                await self._repair(w, policy, "")
        if policy is not None and policy.island_backups:
            await self._backups(policy)

    def _failed(self, w: Workload, detail: str) -> None:
        streak = self._streaks.get(w.id)
        if self.journal.pending(streak):
            assert streak is not None  # noqa: S101 - checked by pending
            self.journal.again(streak, detail=detail)
        else:
            self._streaks[w.id] = self.journal.add(
                Kind.CHECK_FAILED, workload=w.id, name=w.name, detail=detail, count=1
            )

    # -- what it may do ----------------------------------------------------------------

    def _governor(self, policy: Policy, category: Category, target: str) -> tuple[Governor, str]:
        """The policy's governor with what the cluster and this island already spent."""
        governor = Governor(policy)
        key = f"{category}:{target}"
        within = timedelta(minutes=policy.budget.per_minutes)
        earlier = [*self.host.recent_jobs(str(category), target), *self.journal.spent(key, within)]
        governor._history[key] = deque(sorted(earlier))  # the policy's budget, counted here
        return governor, key

    def _may(self, policy: Policy | None, category: Category, target: str) -> str | None:
        """None when the policy lets OpsTend do this without asking, else why not."""
        if policy is None:
            return "unknown_policy"
        if policy.kill_switch:
            return "kill_switch"
        governor, _key = self._governor(policy, category, target)
        decision = governor.decide(category, target, now=self.journal.now())
        if decision.verdict == Verdict.RUN:
            return None
        if decision.verdict == Verdict.RECORD_ONLY:
            return "observe"
        if decision.verdict == Verdict.BLOCKED:
            template = getattr(decision.reason, "template", str(decision.reason))
            return "cooldown" if template.startswith("Cooldown") else "budget"
        return "approval"

    def _spend(self, policy: Policy, category: Category, target: str) -> None:
        within = timedelta(minutes=policy.budget.per_minutes)
        self.journal.spend(f"{category}:{target}", within)

    def _refuse(self, action: str, w: Workload | None, reason: str) -> None:
        key = (action, w.id if w else "")
        before = self._refusals.get(key)
        if self.journal.pending(before) and before is not None and before.get("reason") == reason:
            self.journal.again(before)
            return
        self._refusals[key] = self.journal.add(
            Kind.REFUSED,
            action=action,
            reason=reason,
            workload=w.id if w else None,
            name=w.name if w else None,
            count=1,
        )

    def _held(self, action: str, w: Workload, by: str) -> bool:
        """Whether a job of the cluster holds the application; a person is told why."""
        if not self.host.held(w.id):
            return False
        if by:
            raise IslandError(reason_text("job"))
        self._refuse(action, w, "job")
        return True

    async def _repair(self, w: Workload, policy: Policy | None, by: str) -> dict[str, Any]:
        target = f"service/{app_health.service_id(w.id)}"
        if self._held("restart", w, by):
            return {"done": False, "reason": "job"}
        if not by:
            why = self._may(policy, Category.RESTART, target)
            if why is not None:
                self._refuse("restart", w, why)
                return {"done": False, "reason": why}
        async with self.lock:
            if not self._may_act(by):  # a leader was heard: the cluster decides again
                return {"done": False}
            if not by and policy is not None:
                self._spend(policy, Category.RESTART, target)
            try:
                redeployed = await self.host.repair(w.id)
            except Exception as exc:
                self.journal.add(
                    Kind.RESTART, workload=w.id, name=w.name, ok=False, detail=said(exc), by=by
                )
                return {"done": False, "detail": str(exc)[:MAX_DETAIL]}
            kind = Kind.REDEPLOY if redeployed else Kind.RESTART
            self.journal.add(kind, workload=w.id, name=w.name, ok=True, by=by)
            # Judge the repaired application by new checks, not by the old failures.
            self._probes.pop(w.id, None)
            self._restarts.pop(w.id, None)
            self._streaks.pop(w.id, None)
        if redeployed:
            await self._firewall(policy, by)
        return {"done": True, "redeployed": redeployed}

    async def _firewall(self, policy: Policy | None, by: str) -> None:
        """Rebuild the firewall around this machine's applications, as after a start."""
        if policy is None or policy.kill_switch:
            self._refuse("firewall", None, "unknown_policy" if policy is None else "kill_switch")
            return
        async with self.lock:
            if not self.active:
                return
            try:
                ok, detail = await self.host.firewall()
            except Exception as exc:
                ok, detail = False, str(exc)
            self.journal.add(Kind.FIREWALL, ok=ok, detail="" if ok else detail, by=by)

    # -- backups on this machine -----------------------------------------------------

    def _due(self, w: Workload, policy: Policy) -> bool:
        from opstend.selfmanage import backups as plan

        made = [
            {
                "id": b["id"],
                "workload_id": w.id,
                "name": w.name,
                "kind": "scheduled",
                "state": "complete",
                "created_at": b["at"],
                "host_id": w.host_id or "",
                "stored_on": w.host_id or "",
                "node_id": "",
            }
            for b in self.journal.data["backups"]
            if b.get("workload") == w.id
        ]
        records = [*self.host.backup_records(w.id), *made]
        found = plan.propose(
            [w.model_dump(mode="json")],
            records,
            self.journal.now(),
            policy.window.timezone,
            lambda _id: w.name,
        )
        return any(s.action == "workload.backup" for p in found for s in p.steps)

    async def _backups(self, policy: Policy) -> None:
        for w in self.host.workloads():
            if not self.active or self.host.backup is None or not self._due(w, policy):
                continue
            if self._held("backup", w, ""):
                continue
            target = f"workload/{w.id}"
            why = self._may(policy, Category.BACKUP, target)
            if why is not None:
                self._refuse("backup", w, why)
                continue
            self._spend(policy, Category.BACKUP, target)
            await self._backup(w, "")

    async def _backup(self, w: Workload, by: str) -> dict[str, Any]:
        if self.host.backup is None or self._held("backup", w, by):
            return {"done": False}
        ident = f"{BACKUP_PREFIX}{secrets.token_hex(6)}"
        async with self.lock:
            if not self._may_act(by):
                return {"done": False}
            try:
                made = await self.host.backup(w, ident)
            except Exception as exc:
                self.journal.add(
                    Kind.BACKUP, workload=w.id, name=w.name, ok=False, detail=said(exc), by=by
                )
                return {"done": False, "detail": str(exc)[:MAX_DETAIL]}
            size = int(made.get("bytes") or 0)
            self.journal.data["backups"].append(
                {
                    "workload": w.id,
                    "id": ident,
                    "at": self.journal.now().isoformat(),
                    "bytes": size,
                    "format": str(made.get("format") or ""),
                    "record": made.get("record"),
                }
            )
            self.journal.add(
                Kind.BACKUP, workload=w.id, name=w.name, ok=True, backup=ident, bytes=size, by=by
            )
            await self._prune(w)
        return {"done": True, "backup": ident}

    async def _prune(self, w: Workload) -> None:
        mine = [b for b in self.journal.data["backups"] if b.get("workload") == w.id]
        for old in mine[:-KEEP_BACKUPS]:
            if self.host.forget_backup is not None:
                try:
                    await self.host.forget_backup(w, str(old["id"]), str(old.get("format") or ""))
                except Exception as exc:  # it stays listed and is tried again next time
                    log.warning("could not remove the copy %s: %s", old["id"], exc)
                    continue
            self.journal.data["backups"].remove(old)
        self.journal.save()

    # -- what a person asks for on the island ------------------------------------------

    def _may_act(self, by: str) -> bool:
        """Automatic actions wait until the island acts (`active`); a person may act as
        soon as the machine is cut off, also right after a restart. Either stops the
        moment a leader is heard.
        """
        return self.cut_off if by else self.active

    def _own(self, workload_id: str) -> Workload:
        if not self.cut_off:
            raise IslandError(tr("This machine is connected to the cluster again."))
        found = next((w for w in self.host.workloads() if w.id == workload_id), None)
        if found is None:
            raise IslandError(tr("This application does not run on this machine."))
        return found

    async def restart_by(self, person: str, workload_id: str) -> dict[str, Any]:
        """A person restarts an application of this machine while it is cut off. Like a
        job they approve, it needs no budget; it is recorded in the journal.
        """
        return await self._repair(self._own(workload_id), self.host.policy(), person or "?")

    async def backup_by(self, person: str, workload_id: str) -> dict[str, Any]:
        w = self._own(workload_id)
        policy = self.host.policy()
        if policy is None or not policy.island_backups:
            raise IslandError(reason_text("off" if policy else "unknown_policy"))
        return await self._backup(w, person or "?")

    def apps(self) -> list[dict[str, Any]]:
        out = []
        for w in self.host.workloads():
            history = self._probes.get(w.id, [])
            out.append(
                {
                    "id": w.id,
                    "name": w.name,
                    "checks": [str(r) for r in history],
                    "backups": [b for b in self.journal.data["backups"] if b["workload"] == w.id],
                }
            )
        return out

    # -- handing back --------------------------------------------------------------------

    def report(self) -> dict[str, Any]:
        data = self.journal.data
        return {
            "epoch": data["epoch"],
            "since": data.get("since"),
            "until": data.get("until"),
            "state_from": data.get("state_from"),
            "dropped": int(data.get("dropped") or 0),
            "entries": list(self.journal.entries),
            "codes": dict(data.get("codes") or {}),
            # The backups it still keeps, for the cluster to list with the application's.
            "backups": [b["record"] for b in data["backups"] if b.get("record")],
        }

    async def hand_back(self) -> bool:
        if not self.journal.entries:
            return True
        report = self.report()
        try:
            await self.host.send(report)
        except Exception as exc:  # tried again in a few seconds
            log.info("the island journal could not be handed back yet: %s", exc)
            return False
        self.journal.handed_back(
            max(int(e["seq"]) for e in report["entries"]),
            {str(b.get("id")) for b in report["backups"]},
        )
        log.info(
            "handed the island journal back to the cluster (%d entries)", len(report["entries"])
        )
        return True

    # -- sign-in while cut off -------------------------------------------------------

    def code_step(self, user: str) -> int:
        return int((self.journal.data.get("codes") or {}).get(user, 0))

    def use_code_step(self, user: str, step: int) -> None:
        """A second-factor code used while cut off counts as used; the leader learns it."""
        self.journal.data.setdefault("codes", {})[user] = max(step, self.code_step(user))
        self.journal.save()


# --- the leader's side --------------------------------------------------------------

KIND = "island"  # replicated: per node, what it did while cut off (newest entries)
KEEP_RECORDED = 200
MAX_TEXT = 200


class Refused(ValueError):
    """Not a journal this node may hand back."""


def _clean(entry: Any, allowed: set[str], people: bool) -> dict[str, Any] | None:
    """An entry as sent, reduced to known fields; None when it is not about this machine."""
    if not isinstance(entry, dict):
        raise Refused("an entry is not an object")
    try:
        seq = int(entry["seq"])
        at = datetime.fromisoformat(str(entry["at"])).isoformat()
        kind = Kind(str(entry["kind"]))
    except (KeyError, ValueError, TypeError) as exc:
        raise Refused("an entry cannot be read") from exc
    workload = str(entry.get("workload") or "")[:64]
    if workload and workload not in allowed:
        return None  # not one of its applications
    out: dict[str, Any] = {"seq": seq, "at": at, "kind": str(kind)}
    if workload:
        out["workload"] = workload
    # Only a node with accounts can say that a person acted on it.
    for key in (
        ("name", "detail", "by", "backup", "last")
        if people
        else ("name", "detail", "backup", "last")
    ):
        if entry.get(key) not in (None, ""):
            out[key] = str(entry[key])[: MAX_DETAIL if key == "detail" else MAX_TEXT]
    for key in ("count", "bytes"):
        if isinstance(entry.get(key), int) and entry[key] >= 0:
            out[key] = entry[key]
    if entry.get("ok") is False:
        out["ok"] = False
    if kind == Kind.REFUSED:
        out["reason"] = entry.get("reason") if entry.get("reason") in REASONS else "approval"
        out["action"] = entry.get("action") if entry.get("action") in ACTIONS else "restart"
    return out


def accept(
    store: Any, node: dict[str, Any], report: Any, people: bool = True
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The node's record after this report, and the entries that are new in it."""
    if not isinstance(report, dict) or not isinstance(report.get("entries"), list):
        raise Refused("this is not an island journal")
    if len(report["entries"]) > MAX_ENTRIES:
        raise Refused("more entries than a journal keeps")
    epoch = str(report.get("epoch") or "")[:32]
    if not epoch:
        raise Refused("the journal has no name")
    host = node.get("host_id")
    allowed = {
        w["id"]
        for w in store.list("workload")
        if host and (w.get("host_id") == host or host in w.get("abandoned_on", []))
    }
    before = store.get(KIND, node["id"]) or {}
    same = before.get("epoch") == epoch
    upto = int(before.get("upto", 0)) if same else 0
    fresh = []
    for raw in report["entries"]:
        entry = _clean(raw, allowed, people)
        if entry is not None and entry["seq"] > upto:
            fresh.append(entry)
    fresh.sort(key=lambda e: e["seq"])
    sent = [int(e["seq"]) for e in report["entries"] if isinstance(e, dict) and "seq" in e]
    record = {
        "id": node["id"],
        "node": node["id"],
        "name": str(node.get("name") or node["id"]),
        "epoch": epoch,
        "upto": max([upto, *sent]),
        "entries": [*(before.get("entries", []) if same else []), *fresh][-KEEP_RECORDED:],
        "dropped": int(before.get("dropped", 0)) + max(0, int(report.get("dropped") or 0)),
        "recorded_at": _now().isoformat(),
    }
    if not same and before:  # a new journal; what was recorded before stays
        record["entries"] = [*before.get("entries", []), *fresh][-KEEP_RECORDED:]
    return record, fresh


def adopt(store: Any, node: dict[str, Any], sent: Any, people: bool) -> list[dict[str, Any]]:
    """The backups an island made and still keeps, as records of the cluster: listed with
    the application's backups, restorable, and kept or removed like its own. Only what
    the node can know is taken from it; the rest comes from the cluster's data.
    """
    from opstend.workloads import backups as copies

    if not isinstance(sent, list):
        return []
    host = node.get("host_id")
    out = []
    for raw in sent[:MAX_ENTRIES]:
        try:
            made = copies.Backup.model_validate(raw)
        except (ValueError, TypeError):
            log.warning("an island backup of %s cannot be read", node["id"])
            continue
        doc = store.get("workload", made.workload_id)
        if not made.id.startswith(BACKUP_PREFIX) or doc is None or not host:
            continue
        if doc.get("host_id") != host:
            continue  # not an application of that machine
        before = store.get(copies.KIND, made.id)
        found_there = (
            before is not None
            and before.get("kind") == copies.BackupKind.FOUND
            and before.get("node_id") == node["id"]
            and before.get("workload_id") == made.workload_id
        )
        if before is not None and not found_there:
            continue  # recorded already; a record is never taken over
        w = Workload.model_validate(doc)
        volumes = copies.data_volumes(w)
        kept = [v for v in made.volumes if v.volume in volumes]
        if not kept or len(kept) != len(made.volumes):
            continue
        record = copies.Backup(
            id=made.id,
            workload_id=w.id,
            name=w.name,
            kind=copies.BackupKind.SCHEDULED,
            state="complete",
            created_at=made.created_at,
            host_id=host,
            stored_on=host,
            node_id=node["id"],
            volumes=kept,
            # What a restore deploys comes from the cluster, never from the node.
            workload=w.model_dump(mode="json"),
            downtime_s=max(0.0, float(made.downtime_s)),
            # A node at another site holds no secrets, so no repository password either.
            format=made.format if people else copies.Format.TREE,
            repo_snapshot=made.repo_snapshot[:MAX_TEXT] if people else "",
            added_bytes=made.added_bytes if people else None,
        )
        out.append(record.model_dump(mode="json"))
    return out


async def record(rt: Runtime, node_id: str, report: Any) -> int:
    """On the leader: record a cut-off node's journal in the cluster's history, each
    entry once. The number of entries that were new.
    """
    from opstend.cluster.peers import restricted
    from opstend.workloads import backups as copies

    node = rt.store.get("node", node_id)
    if node is None:
        raise Refused("unknown node")
    people = not restricted(rt.store, rt.raft.voters, node_id)
    doc, fresh = accept(rt.store, node, report, people)
    for kept in adopt(rt.store, node, report.get("backups"), people):
        await rt.write({"op": "put", "kind": copies.KIND, "id": kept["id"], "data": kept})
    before = rt.store.get(KIND, node_id) or {}
    if not fresh and before.get("epoch") == doc["epoch"] and before.get("upto") == doc["upto"]:
        return 0  # sent again: everything is recorded already
    await rt.write({"op": "put", "kind": KIND, "id": node_id, "data": doc})
    for entry in fresh:
        text = tr(
            "While cut off ({at:%Y-%m-%d %H:%M} UTC), {node}: {what}",
            at=datetime.fromisoformat(entry["at"]),
            node=doc["name"],
            what=describe(entry),
        )
        failed = entry.get("ok") is False
        meta = i18n.capture({"title": text})
        # Also in the service log of the leader, in English like the rest of it.
        log.info("%s", i18n.render(meta["title"], i18n.DEFAULT))
        rt.audit.record(
            f"{entry['by']} ({node_id})" if entry.get("by") else node_id,
            f"island.{entry['kind']}",
            f"workload/{entry['workload']}" if entry.get("workload") else f"node/{node_id}",
            "refused" if entry["kind"] == Kind.REFUSED else "failed" if failed else "ok",
            detail={
                "title": text,
                "node": node_id,
                "at": entry["at"],
                "i18n": meta,
            },
        )
    await _codes_used(rt, node, report.get("codes"))
    return len(fresh)


async def _codes_used(rt: Runtime, node: dict[str, Any], codes: Any) -> None:
    """Second-factor codes used on the island stay used everywhere."""
    from opstend.cluster.peers import restricted

    if not isinstance(codes, dict) or restricted(rt.store, rt.raft.voters, node["id"]):
        return  # a node without accounts has no codes to report
    for user_id, step in list(codes.items())[:100]:
        user = rt.store.get("user", str(user_id))
        factor = (user or {}).get("second_factor")
        if not isinstance(step, int) or not factor or step <= int(factor.get("last_step", 0)):
            continue
        assert user is not None  # noqa: S101 - factor came from it
        changed = {**user, "second_factor": {**factor, "last_step": step}}
        await rt.write({"op": "put", "kind": "user", "id": user["id"], "data": changed})


def history(store: Any, limit: int = 100) -> list[dict[str, Any]]:
    """What cut-off nodes did, newest first, for every node's web app."""
    out = []
    for doc in store.list(KIND):
        for entry in doc.get("entries", []):
            out.append({**entry, "node": doc["node"], "node_name": doc.get("name", doc["node"]),
                        "text": describe(entry)})  # fmt: skip
    out.sort(key=lambda e: e["at"], reverse=True)
    return out[:limit]


# --- wiring into a node ---------------------------------------------------------------


def for_runtime(rt: Runtime) -> Island:
    """The island of a running node."""
    from opstend.actions import LiveBackend
    from opstend.cluster.consensus import Role
    from opstend.workloads import backups as copies
    from opstend.workloads.move import Side
    from opstend.workloads.plan import OPSTEND

    me = rt.config.node.id

    def enabled() -> bool:
        if rt.demo or rt.identity is None or rt.removed or not rt.identity.exists:
            return False
        return rt.store.get("node", me) is not None  # it has the cluster's word at all

    def silent_for() -> float:
        return float(rt.raft.clock() - rt.raft.leader_heard_at())

    def policy() -> Policy | None:
        if rt.restricted and rt.store.meta("policy") is None:
            return None  # its view did not say; a default could allow more
        return rt.policy

    def workloads() -> list[Workload]:
        mine = set(rt.own_hosts())
        return [
            Workload.model_validate(doc)
            for doc in rt.store.list("workload")
            if doc.get("host_id") in mine and doc.get("state") in app_health.WATCHED
        ]

    async def repair(workload_id: str) -> bool:
        if not isinstance(rt.backend, LiveBackend):
            raise RuntimeError("no live systems here")
        return await rt.backend.repair(workload_id)

    async def firewall() -> tuple[bool, str]:
        res = await rt.runner_for(me).run([OPSTEND, "isolate"], check=False, timeout=120)
        return res.code == 0, (res.stderr or res.stdout).strip()[-300:]

    def side(w: Workload) -> Side:
        host = rt.store.get("host", w.host_id or "") or {}
        address = str(host.get("address") or rt.config.node.address)
        dns = tuple(directory_resolver.container_dns(rt.store, w.host_id or ""))
        return Side(w.host_id or "", me, address, rt.machines[w.host_id or ""].runner, dns)

    async def backup(w: Workload, ident: str) -> dict[str, Any]:
        here = side(w)
        made = copies.Backup(
            id=ident,
            workload_id=w.id,
            name=w.name,
            kind=copies.BackupKind.SCHEDULED,
            host_id=here.host_id,
            stored_on=here.host_id,
            node_id=me,
            workload=w.model_dump(mode="json"),
        )

        async def pull(
            _target: str, volume: str, source: str, out: dict[str, Any], into: dict[str, Any]
        ) -> dict[str, Any]:
            return await rt.pull_volume_here(volume, source, out, into)  # nothing leaves

        # Into the application's repository on this machine, adding only what changed, as
        # the cluster's backups do; without its password here, a full copy (see create).
        # `known` stays unset: an island never clears what the cluster keeps.
        done = await copies.create(w, made, here, here, pull, key=await repository_key(w.id))
        return {
            "bytes": done.bytes,
            "format": str(done.format),
            "record": done.model_dump(mode="json"),
        }

    async def repository_key(workload_id: str) -> str:
        """The password of the application's backup repositories, as the cluster made it
        with its first backup. An island makes none (that would be a write), and a node at
        another site holds no secrets: both back up as a full copy.
        """
        sid = copies.key_id(workload_id)
        if rt.store.get("secret", sid) is None:
            return ""
        try:
            return str(await asyncio.to_thread(rt.vault.reveal, sid))
        except Exception as exc:
            log.warning("the backup password of %s cannot be read here: %s", workload_id, exc)
            return ""

    async def forget_backup(w: Workload, ident: str, form: str) -> None:
        stub = copies.Backup(
            id=ident, workload_id=w.id, name=w.name, host_id=w.host_id or "",
            stored_on=w.host_id or "", node_id=me,
        )  # fmt: skip
        if form == copies.Format.RESTIC:
            stub.format = copies.Format.RESTIC
            key = await repository_key(w.id)
            if not key:
                raise RuntimeError("the backup password is not known here")
            await copies.delete(stub, side(w).runner, key)
        else:
            await copies.delete(stub, side(w).runner)

    def recent_jobs(category: str, target: str) -> list[datetime]:
        with contextlib.suppress(Exception):
            return [
                j.created_at
                for j in rt.engine.list()
                if j.category == category and j.target == target and j.approved_by == "policy"
            ]
        return []

    async def send(report: dict[str, Any]) -> None:
        if rt.raft.role == Role.LEADER:
            await record(rt, me, report)
        else:
            await rt._forward("/cluster/island", {"report": report})

    def held(workload_id: str) -> bool:
        under_way = (JobState.RUNNING, JobState.VERIFYING)
        return any(
            f"workload/{workload_id}" in rt._touches(job)
            for job in rt.engine.list()
            if job.state in under_way
        )

    return Island(
        Host(
            silent_for=silent_for,
            enabled=enabled,
            policy=policy,
            workloads=workloads,
            runner=lambda host_id: rt.machines[host_id].runner,
            repair=repair,
            firewall=firewall,
            send=send,
            leader_known=lambda: bool(rt.raft.leader_id),
            leader_heard=lambda: rt.raft.led_since_start,
            backup=backup,
            forget_backup=forget_backup,
            backup_records=lambda wid: [
                b for b in rt.store.list(copies.KIND) if b.get("workload_id") == wid
            ],
            recent_jobs=recent_jobs,
            held=held,
        ),
        Journal(None if rt.demo else rt.data_dir / FILE),
    )
