"""An application whose update the stop of a node cut off is started again (#624).

`Runtime._update_left_halfway` marks it (`Workload.cut_off`: the job that was cut off, and
when). From then on self-management proposes the same start a person makes, under the
policy for restarts; the start gives closed data to its containers first and makes missing
containers again. After `attempts.LIMIT` failed starts it asks a person. A start that is
itself cut off counts as a failed one, and the count is in the jobs, so it holds across
restarts and changes of leader.

The mark stops counting once the application is not `failed` any more, a person stopped
it, or another job changed it. An application that failed without being cut off has no
mark and is never started from here.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from opstend.core.jobs import Job, JobState, Step
from opstend.core.models import Node, NodeState
from opstend.core.policy import Category
from opstend.i18n import tr, trn
from opstend.selfmanage import attempts
from opstend.selfmanage.proposal import Proposal

PREFIX = "resume:"
# The steps after which the cut-off update is no longer what the application waits for.
CHANGING = frozenset(
    f"workload.{name}"
    for name in ("power", "deploy", "update", "configure", "restore", "recover", "move",
                 "relocate", "remove", "egress", "rewire", "own_data", "close", "run_action")
)  # fmt: skip


def key(workload_id: str, job_id: str) -> str:
    return f"{PREFIX}{workload_id}:{job_id}"


def waiting(doc: dict[str, Any], jobs: list[Job]) -> attempts.Attempts | None:
    """The starts that failed, when `doc` still waits to be started; else None."""
    mark = doc.get("cut_off") or {}
    if not mark or doc.get("state") != "failed" or doc.get("keep_stopped"):
        return None
    wid = str(doc["id"])
    ours = key(wid, str(mark.get("job")))
    since = datetime.fromisoformat(str(mark["at"]))
    for job in jobs:
        if job.idempotency_key == ours or job.created_at <= since:
            continue
        if job.state in (JobState.REJECTED, JobState.CANCELLED):
            continue
        if any(s.action in CHANGING and s.params.get("workload") == wid for s in job.steps):
            return None
    return attempts.series(j for j in jobs if j.idempotency_key == ours)


def _gave_up(tries: attempts.Attempts) -> str:
    _step, error = attempts.failure(tries.failed[0])
    return trn(
        "Starting it after the cut-off update failed {count} time. The last error: {error}",
        "Starting it after the cut-off update failed {count} times in a row. The last error: "
        "{error}",
        by="count",
        count=tries.count,
        error=str(error).rstrip("."),
    )


def propose(
    workloads: list[dict[str, Any]],
    jobs: list[Job],
    nodes: list[Node],
    now: datetime,
    name: Callable[[str], str],
) -> list[Proposal]:
    down = {n.host_id for n in nodes if NodeState(n.state) in (NodeState.DOWN, NodeState.LEFT)}
    out: list[Proposal] = []
    for doc in workloads:
        tries = waiting(doc, jobs)
        if tries is None or doc.get("host_id") in down or tries.wait(now) > 0:
            continue
        wid, job_id = str(doc["id"]), str(doc["cut_off"]["job"])
        app = str(doc.get("name") or name(wid))
        out.append(
            Proposal(
                Category.RESTART,
                f"workload/{wid}",
                tr("Start {name} again", name=app),
                _gave_up(tries) if tries.exhausted else tr(
                    "Its update stopped halfway, when the node that ran it stopped"
                ),
                [Step(action="workload.power",
                      params={"workload": wid, "action": "start", "cut_off": job_id})],
                key=key(wid, job_id),
                ask=tries.exhausted,
                urgent=True,
            )
        )  # fmt: skip
    return out
