"""Starting again what stands because its machine ran out of memory (#568).

Each thing that still does not run gets one job that only a person starts. It is gone as soon
as the thing runs again, however it was started. Nothing here starts anything by itself.
"""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from opstend import i18n
from opstend.core.jobs import PERSON, Job, JobState, Step, Untouched
from opstend.core.policy import Category
from opstend.i18n import tr
from opstend.memory_guard import events, job
from opstend.state import Fleet

if TYPE_CHECKING:
    from opstend.core.store import Store
    from opstend.runtime import Runtime

KEY = "memory-ended:"
FACTS = events.FACTS
FOR = 7 * 86400  # seconds after which an end is history
AGAIN = 3600  # ended twice within this: starting alone will not do
RESERVE_MB = 2048  # to spare, where no early guard names its own level
STANDING = ("stopped", "failed")


def _doubled(found: list[dict[str, Any]]) -> bool:
    at = sorted(e["at"] for e in found)
    return any(b - a < AGAIN for a, b in itertools.pairwise(at))


def _stopped_since(rt: Runtime, target: str, at: int) -> bool:
    """Somebody stopped it after it was ended: then it stands because they said so."""
    for doc in rt.store.list("job"):
        if doc.get("state") != JobState.SUCCEEDED:
            continue
        if datetime.fromisoformat(doc["created_at"]).timestamp() <= at:
            continue
        for step in doc.get("steps") or []:
            p = step.get("params") or {}
            stops = p.get("action") in ("stop", "shutdown")
            if stops and target in (f"guest/{p.get('guest')}", f"workload/{p.get('workload')}"):
                return True
    return False


def stood(rt: Runtime, now: float | None = None) -> list[dict[str, Any]]:
    """What was ended for lack of memory and still does not run, the guests first."""
    now = time.time() if now is None else now
    docs = rt.store.list(events.KIND)
    if not docs:
        return []
    fleet = rt.fleet()
    guests = fleet.guests()
    hosts = fleet.hosts()
    workloads = {w["id"]: w for w in rt.store.list("workload")}
    out: dict[str, dict[str, Any]] = {}
    for doc in docs:
        host_id = fleet.host_id(str(doc.get("id")))
        ended: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for e in doc.get("events") or []:
            of = e.get("of") or {}
            if e.get("at", 0) > now - FOR and of.get("kind") in ("vm", "lxc", "container"):
                key = of["kind"], str(of.get("app") or of["id"])
                ended.setdefault(key, []).append(e)
        for (kind, ident), found in ended.items():
            at = max(e["at"] for e in found)
            base = {"host": host_id, "at": at, "again": _doubled(found)}
            if kind == "container":
                w = workloads.get(ident)
                if w and w.get("host_id") == host_id and _standing(w):
                    out[f"workload/{ident}"] = _app(w, base)
                continue
            guest = next(
                (g for g in guests if g.host_id == host_id and g.native_id == ident
                 and str(g.kind) == kind), None,
            )  # fmt: skip
            if guest is None:
                continue
            macs = {n.mac.lower() for n in guest.nics if n.mac}
            inside = [h.id for h in hosts if macs & {m.lower() for m in h.macs}]
            apps = [w for w in workloads.values() if w.get("host_id") in inside]
            if guest.state == "stopped":
                if guest.observed and guest.observed.observed_at.timestamp() <= at:
                    continue  # not looked at since
                out[f"guest/{guest.id}"] = {
                    **base, "target": f"guest/{guest.id}", "kind": "guest", "id": guest.id,
                    "name": guest.name, "tags": guest.tags,
                    "need_mb": None, "native": f"{kind}/{guest.native_id}",
                    "carries": sorted(str(w["name"]) for w in apps),
                }  # fmt: skip
            else:
                for w in apps:  # they came down with their guest and did not come back
                    if _standing(w):
                        out[f"workload/{w['id']}"] = {**_app(w, base), "after": guest.name}
    left = [t for t in out.values() if not _stopped_since(rt, t["target"], t["at"])]
    return sorted(left, key=lambda t: (t["kind"] != "guest", t["target"]))


def _standing(w: dict[str, Any]) -> bool:
    return w.get("state") in STANDING and not w.get("keep_stopped")


def _app(w: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    need = (w.get("resources") or {}).get("memory_mb") or None
    return {
        **base, "target": f"workload/{w['id']}", "kind": "workload", "id": w["id"],
        "name": w["name"], "tags": [], "need_mb": need, "native": "", "carries": [],
    }  # fmt: skip


def reserve_mb(store: Store, host_id: str) -> int:
    fleet = Fleet(store)
    for doc in store.list(job.SWITCHED):
        if fleet.host_id(str(doc.get("id"))) == host_id and (early := doc.get("early")):
            return int(early.get("soft_mb") or RESERVE_MB)
    return RESERVE_MB


async def measure(runner: Any) -> tuple[int | None, dict[str, Any]]:
    """(memory available on the host in MB, what each guest is set to); unknown is None."""
    try:
        try:
            done = await runner.run([*FACTS, "--quick"], check=False, timeout=15)
        except PermissionError:  # an agent of an earlier version
            done = None
        if done is None or done.code != 0:  # an earlier version answers only in full
            done = await runner.run(FACTS, check=False, timeout=45)
        said = json.loads(done.stdout)
        return said["memory"]["available_mb"], dict(said.get("configured") or {})
    except (PermissionError, RuntimeError, OSError, ValueError, KeyError, TypeError):
        return None, {}


def _need(thing: dict[str, Any], configured: dict[str, Any]) -> int | None:
    """What starting it takes. With ballooning nobody can say."""
    if thing["kind"] != "guest":
        return int(thing["need_mb"]) if thing["need_mb"] else None
    said = configured.get(thing["native"]) or {}
    return None if said.get("balloon") else said.get("mb")


def _gb(mb: int) -> Any:
    return i18n.tenths(round(mb / 1024, 1))


def _memory_sentence(need: int | None, free: int | None, reserve: int) -> str:
    if free is None:
        return tr("How much memory is free there is not known.")
    if need is None:
        return tr(
            "How much it takes is not known; {free} GB were free when this was offered "
            "(checked again at the start), and {reserve} GB of them should stay free.",
            free=_gb(free), reserve=_gb(reserve),
        )  # fmt: skip
    if free >= need + reserve:
        return tr(
            "There is memory for it: it takes {need} GB; {free} GB were free when this "
            "was offered (checked again at the start).",
            need=_gb(need), free=_gb(free),
        )  # fmt: skip
    return tr(
        "Too little memory is free: it takes {need} GB and {reserve} GB should stay free, "
        "{free} GB were free when this was offered, {missing} GB were missing. The job "
        "checks again and does not start it where it is still too little; free memory "
        "first, or start it all the same from the job.",
        need=_gb(need), reserve=_gb(reserve), free=_gb(free),
        missing=_gb(need + reserve - free),
    )  # fmt: skip


def cause(thing: dict[str, Any], host: str) -> str:
    when = datetime.fromtimestamp(thing["at"], UTC).strftime("%Y-%m-%d %H:%M UTC")
    if after := thing.get("after"):
        said = tr(
            "On {host} memory ran out at {time}; {guest}, which carries {name}, was ended. "
            "It has not come back since.", host=host, time=when, guest=after, name=thing["name"],
        )  # fmt: skip
    else:
        said = tr(
            "On {host} memory ran out at {time}; {name} was ended. It has not run since.",
            host=host, time=when, name=thing["name"],
        )  # fmt: skip
    if thing["carries"]:
        said = tr(
            "{said} Start it first: it carries {names}.",
            said=said, names=", ".join(thing["carries"][:8]),
        )  # fmt: skip
    if thing["again"]:
        said = tr(
            "{said} It was ended again within an hour: find out what holds the memory "
            "before starting it once more.", said=said,
        )  # fmt: skip
    return said


async def wanted(rt: Runtime) -> list[dict[str, Any]]:
    if rt.demo or not (things := stood(rt)):
        return []
    jobs: dict[str, list[Job]] = {}
    for doc in rt.store.list("job"):
        if str(doc.get("idempotency_key") or "").startswith(KEY):
            jobs.setdefault(doc["idempotency_key"], []).append(Job.model_validate(doc))
    names = {h.id: h.name for h in rt.fleet().hosts()}
    measured: dict[str, tuple[int | None, dict[str, Any]]] = {}
    out = []
    for thing in things:
        key = f"{KEY}{thing['target']}:{thing['at']}"
        made = jobs.get(key) or []
        if any(j.state == JobState.REJECTED for j in made):
            continue  # a person said no
        item = {
            "target": thing["target"], "key": key, "ask": True,
            "category": Category.POWER,
            "rule": tr("Nothing is started by itself: it waits for your approval"),
            "title": tr("Start {name} again", name=thing["name"]),
        }  # fmt: skip
        said = cause(thing, names.get(thing["host"], thing["host"]))
        if any(j.state in (JobState.FAILED, JobState.ROLLED_BACK) for j in made):
            out.append({**item, "reason": said, "steps": []})  # its job says what was wrong
            continue
        if made:  # the job stands as it was asked: measured once
            latest = max(made, key=lambda j: j.created_at)
            out.append({**item, "reason": latest.stored_text("reason"), "steps": latest.steps})
            continue
        host = thing["host"]
        if host not in measured:
            runner = rt.host_runner(host)
            measured[host] = await measure(runner) if runner else (None, {})
        free, configured = measured[host]
        need = _need(thing, configured)
        reserve = reserve_mb(rt.store, host)
        params: dict[str, Any] = {"action": "start", "fits": need or 0, PERSON: True}
        params["guest" if thing["kind"] == "guest" else "workload"] = thing["id"]
        out.append({
            **item,
            "reason": tr(
                "{cause} {memory}", cause=said, memory=_memory_sentence(need, free, reserve)
            ),
            "steps": [Step(action=f"{thing['kind']}.power", params=params)],
        })  # fmt: skip
    return out


def explain(rt: Runtime, incidents: Iterable[Any]) -> None:
    """What else needs a person because something was ended says so as well."""
    if rt.demo:
        return
    things = stood(rt)
    names = {h.id: h.name for h in rt.fleet().hosts()} if things else {}
    for incident in incidents:
        for thing in things:
            of_directory = incident.id == "directory-unreachable" and (
                "opstend-directory" in thing["tags"]
            )
            if of_directory or (
                incident.target == thing["target"] and not incident.id.startswith(KEY)
            ):
                incident.detail = tr(
                    "{said} Cause: {cause}", said=incident.detail,
                    cause=tr(
                        "{name}: {what}", name=thing["name"],
                        what=cause(thing, names.get(thing["host"], thing["host"])),
                    ),
                )  # fmt: skip
                break


async def check(runner: Any, params: dict[str, Any], reserve: int, native: str) -> None:
    """Before an offered start: there is memory for it, measured now. Raises otherwise."""
    free, configured = await measure(runner) if runner else (None, {})
    if free is None:
        raise Untouched(
            tr(
                "Nothing was started: how much memory is free there could not be measured. "
                "Start it all the same from the job if you want to."
            )
        )
    need = int(params.get("fits") or 0) or None
    if native:  # as the guest is set now
        need = _need({"kind": "guest", "native": native}, configured)
    if need is None and free < reserve:
        raise Untouched(
            tr(
                "Nothing was started: {free} GB of memory are free and {reserve} GB should "
                "stay free; how much it takes is not known.",
                free=_gb(free),
                reserve=_gb(reserve),
            )
        )
    need = need or 0
    if free < need + reserve:
        raise Untouched(
            tr(
                "Nothing was started: {missing} GB of memory are missing ({free} GB are free, "
                "it takes {need} GB and {reserve} GB should stay free).",
                missing=_gb(need + reserve - free),
                free=_gb(free),
                need=_gb(need),
                reserve=_gb(reserve),
            )
        )
