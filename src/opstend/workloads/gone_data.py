"""An application's volumes are not on its host: lost, or only the disk not there (#1121).

"Lost" is only said when nothing else explains it: every file system the volumes are
expected on is mounted, and it is the same one as when the data was last seen. Whoever is
not sure says "unknown", and nothing is offered that would make empty data.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.core.jobs import Step, Untouched
from opstend.core.policy import Category
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.selfmanage.proposal import Proposal
from opstend.workloads import stored_adapters
from opstend.workloads.backends import DEFAULT_RUNTIME, runtime_of
from opstend.workloads.backups import OPSTEND, data_volumes, missing_data
from opstend.workloads.models import Workload

log = logging.getLogger("opstend.workloads")

# These bring data with them, or run beside the application's own volumes.
BRINGS_DATA = frozenset(
    {"workload.restore", "workload.recover", "workload.test", "workload.verify_backup"}
)


@dataclass(frozen=True)
class Verdict:
    kind: str  # there | lost | disk | unknown
    names: list[str] = field(default_factory=list)  # the volumes that are not there
    mount: str = ""  # expected and not mounted
    id: str = ""  # of the file system under the volumes; kept while the data is there


async def _mounts(runner: Runner) -> dict[str, str]:
    result = await runner.run([OPSTEND, "storage-mounts"], check=False, timeout=90)
    lines = (result.stdout or "").strip().splitlines()
    try:
        found = json.loads(lines[-1]) if result.code == 0 and lines else {}
        return {k: str(found[k]) for k in ("state", "mount", "id")}
    except (ValueError, KeyError, TypeError):  # an earlier version does not know it
        return {"state": "unknown", "mount": "", "id": ""}


async def look(w: Workload, runner: Runner, known_id: str = "") -> Verdict:
    """What became of the volumes of `w`; `known_id` as an earlier look found it."""
    names = await missing_data(w, runner)
    host = await _mounts(runner)
    ident = host["id"]
    if not names:
        return Verdict("there", id=ident)
    if host["state"] == "missing":
        return Verdict("disk", names, mount=host["mount"])
    if host["state"] != "there":
        return Verdict("unknown", names)
    # "machine file-system": on a replacement machine no disk of the old one is awaited.
    if known_id and ident != known_id and ident.split()[:1] == known_id.split()[:1]:
        return Verdict("disk", names)
    return Verdict("lost", names, id=ident)


def can_set_up_again(w: Workload) -> bool:
    """It has volumes, and none of them is ever backed up: there is nothing to wait for."""
    return any(s.volumes for s in w.services) and not data_volumes(w)


def said(kind: str, names: list[str], mount: str) -> str:
    listed = ", ".join(names)
    if kind == "lost":
        return tr(
            "The data of this application is lost ({names}), and there is no backup of it. "
            "Nothing is started with empty data.",
            names=listed,
        )
    if mount:
        return tr(
            "The disk with the data of this application is not mounted on its host ({mount}). "
            "Nothing is started until it is back.",
            mount=mount,
        )
    return tr(
        "The data of this application is not where it was on its host ({names}): its disk is "
        "probably missing. Nothing is started until it is back.",
        names=listed,
    )


def blocked(store: Store, action: str, params: dict[str, Any]) -> str:
    """Why a step of a job may not run for want of the application's data, or ""."""
    workload = params.get("workload")
    if action == "service.restart":
        workload = (store.get("service", str(params.get("service"))) or {}).get("workload_id")
    elif not stored_adapters.starts(action, params) or action in BRINGS_DATA:
        return ""
    if action == "workload.deploy" and params.get("empty"):
        return ""  # looked at again as it runs (`may_set_up_empty`)
    gone = (store.get("workload", str(workload)) or {}).get("data_gone")
    return said(gone["kind"], gone["names"], gone.get("mount", "")) if gone else ""


async def may_set_up_empty(w: Workload, runner: Runner) -> None:
    """Right before empty data is made: only where it is still lost, not merely away."""
    if not can_set_up_again(w):
        raise Untouched(tr("This application has data that can be restored from a backup."))
    found = await look(w, runner, w.storage_id)
    if found.kind == "there":
        raise Untouched(tr("The data of this application is there again. Nothing was changed."))
    if found.kind != "lost":
        raise Untouched(
            tr("Whether the data is lost cannot be told right now. Check the host's disks.")
        )


async def survey(
    store: Store,
    save: Callable[[dict[str, Any]], Awaitable[Any]],
    runner_of: Callable[[str], Runner | None],
    busy: set[str],
) -> None:
    """Look for the volumes of every installed application: note what is gone, and take it
    back when it is there again. What cannot be told changes nothing."""
    for doc in store.list("workload"):
        w = Workload.model_validate(doc)
        if (
            not w.has_data
            or not w.host_id
            or w.guest
            or runtime_of(w) != DEFAULT_RUNTIME
            or w.state not in ("running", "stopped", "failed")
            or w.id in busy
            or (runner := runner_of(w.host_id)) is None
        ):
            continue
        try:
            found = await look(w, runner, w.storage_id)
        except Exception as exc:
            log.info("the volumes of %s were not looked at: %s", w.id, exc)
            continue
        if found.kind == "unknown":
            continue
        now = store.get("workload", w.id)
        if now is None or now.get("state") != doc.get("state"):
            continue  # something happened meanwhile; the next round looks again
        before = now.get("data_gone")
        if found.kind == "there":
            if not before and now.get("storage_id", "") == found.id:
                continue
            changed = {k: v for k, v in now.items() if k != "data_gone"}
            changed["storage_id"] = found.id
            if before:
                changed = i18n.with_text(changed, "message", "") | {"state": before["was"]}
        else:
            gone = {"kind": found.kind, "names": found.names, "mount": found.mount}
            gone["was"] = before["was"] if before else str(now.get("state"))
            if before == gone:
                continue
            text = said(found.kind, found.names, found.mount)
            changed = i18n.with_text(now, "message", text) | {"state": "failed", "data_gone": gone}
        await save(changed)


def proposals(workloads: list[dict[str, Any]], name: Callable[[str], str]) -> list[Proposal]:
    """One question to a person per host: set up again what is lost for good. Several
    applications of one host without their data are told together."""
    hosts: dict[str, list[Workload]] = {}
    for doc in workloads:
        if doc.get("data_gone"):
            w = Workload.model_validate(doc)
            hosts.setdefault(str(w.host_id), []).append(w)
    out = []
    for host, gone in sorted(hosts.items()):
        again = sorted(
            (w for w in gone if (w.data_gone or {}).get("kind") == "lost" and can_set_up_again(w)),
            key=lambda w: w.id,
        )
        steps = [
            Step(action="workload.deploy", params={"workload": w.id, "host": host, "empty": True})
            for w in again
        ]
        if len(gone) == 1:
            if not steps:
                continue  # its page says what happened and offers what there is
            w = gone[0]
            target, key = f"workload/{w.id}", f"set-up-again:{w.id}"
            title = tr("Set up {name} again, empty", name=name(w.id))
            reason = said("lost", (w.data_gone or {})["names"], "")
        else:
            target, key = f"host/{host}", f"data-gone:{host}"
            title = tr("Data of several applications on {host} is not there", host=name(host))
            reason = tr(
                "{names} are without their data at once, which usually is the disk: check the "
                "host's disks before anything else.",
                names=", ".join(sorted(name(w.id) for w in gone)),
            )
        out.append(
            Proposal(Category.DEPLOY, target, title, reason, steps, ask=bool(steps), key=key)
        )
    return out
