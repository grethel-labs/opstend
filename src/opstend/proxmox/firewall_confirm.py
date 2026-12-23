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


async def forget(rt: Runtime) -> None:
    """Take away what jobs that ended left behind."""
    for kind in (WAIT, CONFIRMED):
        for doc in rt.store.list(kind):
            job = rt.store.get("job", str(doc["id"]))
            if job is None or JobState(job["state"]) in TERMINAL:
                await rt.write({"op": "delete", "kind": kind, "id": str(doc["id"])})


def leads(rt: Any, job: Job) -> bool:
    """Whether this node still runs the job (`Engine._deposed`)."""
    from opstend.cluster.consensus import Role

    return bool(rt.raft.role == Role.LEADER and rt.raft.term == job.term)
