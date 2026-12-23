"""A person confirms the first enabling of a Proxmox firewall (#713).

OpsTend's own checks prove that OpsTend still gets in, not that a person does. So who turns
a firewall on may ask to confirm it: OpsTend turns it on, checks and watches as always, but
does not let go of the host's timer (`firewall_guard`). It waits until a person signed in to
the web app says "I can get in", checks once more with new connections, and only then
confirms to the host. When nobody says so in time, the host turns the firewall off by itself:
that timer is the only way back, there is no second one here.

Two replicated documents per job, each with one writer, so that neither overwrites the other:

* `firewall_wait` (whoever runs the job): the timer's id and host, until when, and what the
  level held before. `making` until everything was checked, then `waiting`; `ended` once it
  was taken back, with the reason.
* `firewall_confirmed` (any node, when the person presses the button): who and when.

How it ended (`outcomes`) is read from the job and the `firewall_wait` document, which stays
after the job ended: until the next enabling of the same level, or the job is gone. That a
person saw it is theirs alone, one `firewall_seen` document per job and person: somebody
else's "seen" hides nothing from them.

With these the job carries on after OpsTend restarts (`FirewallWrite.survives_restart`): one
that waits goes on waiting; one that was stopped before it waited is taken back at once.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend.core.jobs import TERMINAL, Job, JobState
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

WAIT = "firewall_wait"
CONFIRMED = "firewall_confirmed"
SEEN = "firewall_seen"
ACTION = "proxmox.firewall"
FEATURE = "firewall-confirm"  # a node that knows who confirms, and keeps the promise
MAKING, WAITING, ENDED = "making", "waiting", "ended"
MINUTES = 10  # what a person gets unless they choose
MIN_SECONDS, MAX_SECONDS = 180, 1800  # OpsTend watches for two minutes of it


class LostLead(Exception):
    """Another node leads now and carries the job on: this one leaves everything as it is."""


def by_person(params: dict[str, Any]) -> bool:
    """Whether the step's change waits for a person."""
    return dict(params.get("change") or {}).get("confirm") == "person"


def not_yet(rt: Any) -> str:
    """Why a person cannot confirm yet: a node of an earlier version would confirm to the
    host by itself. "" when every node knows it."""
    from opstend.workloads import holdback

    old = holdback.old_nodes(rt, FEATURE)
    if not old:
        return ""
    return tr(
        "You can confirm it yourself once OpsTend is updated on these nodes: {names}. Until "
        "then OpsTend confirms it after its checks.",
        names=", ".join(old),
    )


def until(doc: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(str(doc["until"]))


def waiting(rt: Runtime) -> list[dict[str, Any]]:
    """What waits for a person, for the page. It asks no Proxmox system: also when OpsTend
    no longer reaches one, the page says until when and what happens."""
    out = []
    for doc in rt.store.list(WAIT):
        if doc.get("state") not in (MAKING, WAITING):
            continue
        job = rt.store.get("job", str(doc["id"]))
        if job is None or JobState(job["state"]) in TERMINAL:
            continue
        said = rt.store.get(CONFIRMED, str(doc["id"]))
        out.append(
            {
                "job": doc["id"],
                "cluster": doc["cluster"],
                "ready": doc["state"] == WAITING,
                "until": doc["until"],
                "nodes": doc.get("nodes") or [],
                "confirmed_by": said["by"] if said else None,
            }
        )
    return out


async def confirm(rt: Runtime, cluster: str, job_id: str, person: str) -> dict[str, Any]:
    """A person got in. Raises `ValueError` with a sentence when it is too late. This only
    says so: the job checks once more, then confirms to the host."""
    found = next((w for w in waiting(rt) if (w["cluster"], w["job"]) == (cluster, job_id)), None)
    if found is None or until(found) <= datetime.now(UTC):
        raise ValueError(
            tr("This no longer waits for you. Look at the job to see whether the firewall is on.")
        )
    if not found["ready"]:
        raise ValueError(tr("OpsTend is still checking. Confirm when it says that it waits."))
    if found["confirmed_by"] is None:
        doc = {"id": job_id, "by": person, "at": datetime.now(UTC).isoformat()}
        await rt.write({"op": "put", "kind": CONFIRMED, "id": job_id, "data": doc})
        rt.audit.record(person, "firewall.confirm", f"pve:{cluster}", job_id=job_id)
    return {"job": job_id, "confirmed_by": found["confirmed_by"] or person}


def _ended(rt: Runtime) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """The waits whose job ended, with the job."""
    out = []
    for doc in rt.store.list(WAIT):
        job = rt.store.get("job", str(doc["id"]))
        if job is not None and JobState(job["state"]) in TERMINAL:
            out.append((doc, job))
    return out


def _how(doc: dict[str, Any], job: dict[str, Any]) -> str:
    """`on`, `back`, or `unknown`: the job ended without noting that it took it back."""
    state = JobState(job["state"])
    if state == JobState.SUCCEEDED:
        return "on"
    return "back" if doc.get("state") == ENDED or state == JobState.ROLLED_BACK else "unknown"


def outcomes(rt: Runtime, person: str) -> list[dict[str, Any]]:
    """How the enablings that waited for a person ended, as far as `person` has not said
    that they saw it. A later change of the same level that succeeded replaces the news."""
    changed: dict[str, str] = {}  # target -> when the newest successful change was asked for
    for job in rt.store.list("job"):
        steps = job.get("steps") or []
        if job.get("state") == JobState.SUCCEEDED and any(s.get("action") == ACTION for s in steps):
            target = str(job.get("target"))
            changed[target] = max(changed.get(target, ""), str(job.get("created_at") or ""))
    out = []
    for doc, job in _ended(rt):
        id_ = str(doc["id"])
        if rt.store.get(SEEN, f"{id_}:{person}") is not None:
            continue
        if changed.get(str(job.get("target")), "") > str(job.get("created_at") or ""):
            continue
        how = _how(doc, job)
        said = rt.store.get(CONFIRMED, id_)
        own: list[dict[str, Any]] = job.get("steps") or []
        step = next((s for s in own if s.get("action") == ACTION), None) or {}
        out.append(
            {
                "job": id_,
                "cluster": doc["cluster"],
                "node": (doc.get("where") or {}).get("node") or "",
                "how": how,
                "reason": "" if how == "on" else str(step.get("error") or job.get("message") or ""),
                "at": job.get("updated_at"),
                "confirmed_by": said["by"] if said else None,
            }
        )
    return sorted(out, key=lambda o: str(o["at"]), reverse=True)


async def seen(rt: Runtime, cluster: str, job_id: str, person: str) -> None:
    """A person saw how it ended: not shown to them again. Raises `ValueError` for what has
    not ended."""
    if not any((d["cluster"], d["id"]) == (cluster, job_id) for d, _job in _ended(rt)):
        raise ValueError(tr("There is no such result."))
    doc = {"job": job_id, "by": person, "at": datetime.now(UTC).isoformat()}
    await rt.write({"op": "put", "kind": SEEN, "id": f"{job_id}:{person}", "data": doc})


async def forget(rt: Runtime, replaced: tuple[str, dict[str, Any]] | None = None) -> None:
    """Take away what belongs to no job, and what ended at the level (`cluster`, `where`)
    that is about to be enabled again."""
    gone: set[str] = set()
    for doc in rt.store.list(WAIT):
        job = rt.store.get("job", str(doc["id"]))
        old = (doc.get("cluster"), doc.get("where")) == replaced
        if job is None or (old and JobState(job["state"]) in TERMINAL):
            gone.add(str(doc["id"]))
    kept = {str(d["id"]) for d in rt.store.list(WAIT)} - gone
    for id_ in gone:
        await rt.write({"op": "delete", "kind": WAIT, "id": id_})
    for said in rt.store.list(CONFIRMED):
        if str(said["id"]) not in kept:
            await rt.write({"op": "delete", "kind": CONFIRMED, "id": str(said["id"])})
    for mark in rt.store.list(SEEN):
        if str(mark["job"]) not in kept:
            id_ = f"{mark['job']}:{mark['by']}"
            await rt.write({"op": "delete", "kind": SEEN, "id": id_})


def leads(rt: Any, job: Job) -> bool:
    """Whether this node still runs the job (`Engine._deposed`)."""
    from opstend.cluster.consensus import Role

    return bool(rt.raft.role == Role.LEADER and rt.raft.term == job.term)
