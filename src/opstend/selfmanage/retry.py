"""When the rules start a job again that failed (#1058).

A job the rules started and that failed is proposed again at the next look. While a server
it needs does not answer, another try would fail the same way, so none is made; it is
made as soon as the server answers again. Other failures in a row make the pause longer
each time. A job that works, or one a person started or moved, starts the count anew.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

from opstend.core import host_names
from opstend.core.jobs import Engine, Job, JobState
from opstend.core.models import NodeState
from opstend.core.policy import Category
from opstend.i18n import tr, trn
from opstend.selfmanage.proposal import Proposal
from opstend.workloads.catalog import load_builtin

# A security measure is not left waiting as long as the others.
SECURITY = {Category.HARDENING, Category.QUARANTINE, Category.NETWORK}
LONGEST = timedelta(days=1)
LONGEST_SECURITY = timedelta(hours=6)

_SILENT = (NodeState.SUSPECT, NodeState.DOWN)
_OVER = (JobState.SUCCEEDED, JobState.FAILED, JobState.ROLLED_BACK)
_FAILED = (JobState.FAILED, JobState.ROLLED_BACK)


class Retries:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        # Kept in memory, as the cooldowns are: what was held for an absent server, and
        # since when it has been back.
        self._away: set[str] = set()
        self._back: dict[str, datetime] = {}

    def held(self, p: Proposal, cooldown_minutes: int, now: datetime) -> tuple[str, str] | None:
        """Why the proposal is not started now, as (the incident's state, what happens), or
        None."""
        if not p.key:
            return None
        jobs = [j for j in self.engine.list() if j.idempotency_key == p.key]
        if any(not _closed(j) for j in jobs):
            return None  # one waits or runs: nothing new is started anyway
        over = sorted((j for j in jobs if j.state in _OVER), key=lambda j: j.created_at)
        if not over or over[-1].state not in _FAILED or not over[-1].by_policy:
            return None
        if away := self._silent(p):
            self._away.add(p.key)
            return "needs_operator", tr(
                "It waits for {host}, which does not answer. OpsTend starts it again as soon "
                "as that server answers.",
                host=", ".join(away),
            )
        if p.key in self._away:
            self._away.discard(p.key)
            self._back[p.key] = now
        since = self._back.get(p.key)
        failed = 0
        for job in reversed(over):
            if job.state not in _FAILED or not job.by_policy:
                break
            if since is not None and job.created_at < since:
                break
            failed += 1
        if failed < 2:  # once: the cooldown is the pause
            return None
        longest = LONGEST_SECURITY if p.security or p.category in SECURITY else LONGEST
        pause = min(longest, timedelta(minutes=cooldown_minutes) * 2 ** min(failed - 1, 20))
        left = over[-1].updated_at + pause - now
        if left <= timedelta(0):
            return None
        return "waiting", trn(
            "After {count} failure in a row OpsTend waits longer before the next try: about "
            "{minutes} min from now.",
            "After {count} failures in a row OpsTend waits longer before the next try: about "
            "{minutes} min from now.",
            count=failed,
            minutes=max(1, round(left.total_seconds() / 60)),
        )

    def _silent(self, p: Proposal) -> list[str]:
        """The names of the servers the proposal needs that do not answer."""
        store = self.engine.store
        states: dict[str, list[str]] = {}
        for node in store.list("node"):
            if node.get("host_id"):
                states.setdefault(str(node["host_id"]), []).append(str(node.get("state")))
        return sorted(
            host_names.name_of(store, h)
            for h in set(self._hosts(p))
            if h in states and all(s in _SILENT for s in states[h])
        )

    def _hosts(self, p: Proposal) -> Iterator[str]:
        store = self.engine.store
        kind, _, ident = p.target.partition("/")
        if kind == "host":
            yield ident
        elif kind == "workload":
            yield str((store.get("workload", ident) or {}).get("host_id") or "")
        entry = False
        for step in p.steps:
            if host := step.params.get("host"):
                yield str(host)
            if workload := step.params.get("workload"):
                yield str((store.get("workload", str(workload)) or {}).get("host_id") or "")
            entry = entry or step.action.startswith(("entry.", "publication."))
        if entry:
            from opstend.entry import service as entry_service  # it imports the reconciler

            # The public entry is told of its applications: their servers count too.
            for w in entry_service.entries(store, load_builtin()):
                yield str(w.host_id or "")


def _closed(job: Job) -> bool:
    return job.state in (*_OVER, JobState.REJECTED, JobState.CANCELLED)
