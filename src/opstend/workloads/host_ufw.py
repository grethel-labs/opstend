"""A ufw on the host, and what an application's containers need through it (#944).

What is opened is named in the job that opens it and takes a person's approval; the
application's record then carries it (`Workload.opens`) and every later deployment keeps
it. The host notes it and keeps its rules with the networks (`workloads.app_rules`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from typing import TYPE_CHECKING, Any

from opstend.i18n import joined, tr
from opstend.logtext import one_line
from opstend.workloads import guest_reach
from opstend.workloads.backends import traits_of
from opstend.workloads.models import Egress, Opens, Workload, WorkloadState
from opstend.workloads.plan import OPSTEND, own_ports

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.ufw")
NOTICE_WAIT_S = 4.0  # a page asks this: it must not wait for a host that is away


def opening(w: Workload) -> Opens:
    """All its containers need: its released ports and, if it has one, its way out."""
    ports = sorted({f"{port}/{protocol}" for port, protocol in own_ports(w)})
    return Opens(ports=ports, out=Egress(w.network.egress) != Egress.NONE or bool(w.wiring))


async def _tell(runner: Any, request: dict[str, Any]) -> dict[str, Any]:
    done = await runner.run(
        [OPSTEND, "guest-forward"], input_data=json.dumps(request).encode(), timeout=600
    )
    found: dict[str, Any] = json.loads(done.stdout or "{}")
    return found


async def allow(runner: Any, w: Workload, opens: Opens) -> list[str]:
    """Note on the host what was approved, and open it (`workloads.app_rules`); what a
    rule of a person keeps shut all the same."""
    request = {"action": "allow", "workload": w.id, "release": opens.ports, "out": opens.out}
    return list((await _tell(runner, request)).get("kept_closed") or [])


async def shut(runner: Any, w: Workload) -> list[str]:
    """What a rule of a person keeps shut for `w` on this host; [] where unknown."""
    try:
        found = await _tell(runner, {"action": "look", "workload": w.id, "ports": []})
    except Exception:
        return []
    return list(found.get("kept_closed") or [])


class Grant:
    """What the job of a deployment opens. The plan opens it (`w.opens`); the record
    keeps it only once the plan held, and a plan that failed leaves what was before."""

    def __init__(self, job: dict[str, Any] | None, w: Workload, asked: dict[str, Any]) -> None:
        self.app, self.before = w.id, w.opens
        self.new = granted(job, w, asked)
        if self.new:
            w.opens = self.new

    def held(self, doc: dict[str, Any]) -> None:
        if self.new:
            doc["opens"] = self.new.model_dump()

    async def failed(self, runner: Any) -> None:
        if not self.new or self.new == self.before:
            return
        request: dict[str, Any] = {"action": "revoke", "workload": self.app}
        if self.before:
            request |= {"action": "allow", "release": self.before.ports, "out": self.before.out}
        with contextlib.suppress(Exception):  # the failure of the plan is the one to say
            await _tell(runner, request)


def granted(job: dict[str, Any] | None, w: Workload, asked: dict[str, Any]) -> Opens | None:
    """What this job opens: what it names, as far as the application has it, and only
    where a person approved the job. A policy opens nothing."""
    if not job or job.get("approved_by") in (None, "", "policy"):
        return None
    has, wanted = opening(w), Opens.model_validate(asked)
    return Opens(ports=[p for p in has.ports if p in wanted.ports], out=has.out and wanted.out)


async def _look(rt: Runtime, w: Workload, host_id: str) -> dict[str, Any] | None:
    """What the host says about its ufw and this application; None where no ufw closes
    containers in, or the host cannot be asked."""
    if not traits_of(w.runtime).shares_host_ports:  # in a machine of its own, that machine's matter
        return None
    try:
        side, _host = guest_reach.side_of(rt, host_id)
        found = await guest_reach.ask(side, action="look", workload=w.id, ports=[])
    except Exception as exc:  # no agent here (demo), an earlier version, or silent
        log.info("could not read the firewall of %s: %s", one_line(host_id), one_line(exc))
        return None
    return found if found.get("firewall") == "ufw" else None


async def needed(rt: Runtime, w: Workload, host_id: str) -> Opens | None:
    """What a deployment on this host should ask to open; None where nothing is to open."""
    return opening(w) if await _look(rt, w, host_id) is not None else None


def _held(w: Workload, port: str) -> str:
    """The port its host holds for the container's `port` (`80/tcp`): what a person knows.
    The rule itself is on the container's, which the packet names once forwarded."""
    number, _, protocol = port.partition("/")
    return f"{w.host_port(int(number), protocol)}/{protocol}"


def _ports(w: Workload, ports: list[str]) -> str:
    return ", ".join(_held(w, p) for p in ports)


def kept_text(host: str, w: Workload, kept: list[str]) -> str:
    """What a rule of a person keeps shut although it was approved."""
    what = [
        tr("name resolution")
        if k == "names"
        else tr("the way to the internet")
        if k == "internet"
        else _held(w, k)
        for k in kept
    ]
    return tr(
        "A ufw rule of your own on {host} keeps this closed for {name}: {what}. OpsTend "
        "leaves your rule as it is.",
        host=host,
        name=w.name,
        what=joined(what, ", "),
    )


def text(host: str, w: Workload, opens: Opens) -> str:
    """The sentence of the job: what a person approves."""
    said = {"host": host, "name": w.name, "ports": _ports(w, opens.ports)}
    if opens.ports and opens.out:
        return tr(
            "ufw on {host} is opened for {name}: name resolution, its way out to the "
            "internet, and these ports for everyone who reaches {host}: {ports}.",
            **said,
        )
    if opens.ports:
        return tr(
            "ufw on {host} is opened for {name}: name resolution and these ports for "
            "everyone who reaches {host}: {ports}.",
            **said,
        )
    if opens.out:
        return tr(
            "ufw on {host} is opened for {name}: name resolution and its way out to the internet.",
            **said,
        )
    return tr("ufw on {host} is opened for {name}: name resolution.", **said)


def _missing(w: Workload) -> Opens:
    """What it needs that nobody approved yet."""
    has, done = opening(w), w.opens or Opens()
    return Opens(ports=[p for p in has.ports if p not in done.ports], out=has.out and not done.out)


def _lacks(w: Workload) -> bool:
    missing = _missing(w)
    return w.opens is None or bool(missing.ports) or missing.out


async def pending(rt: Runtime, host_id: str) -> dict[str, dict[str, Any]]:
    """The applications installed on this host whose containers a ufw there shuts in, and
    what each needs: for the one job a person approves."""
    found: dict[str, dict[str, Any]] = {}
    for doc in rt.store.list("workload"):
        w = Workload.model_validate(doc)
        if w.host_id != host_id or w.state in (WorkloadState.REMOVED, WorkloadState.DRAFT):
            continue
        if _lacks(w) and await needed(rt, w, host_id) is not None:
            found[w.id] = opening(w).model_dump()
    return found


async def closed(rt: Runtime, w: Workload, host: str) -> str:
    """What does not work for an application behind a ufw; "" when nothing is missing."""
    if w.state in (WorkloadState.REMOVED, WorkloadState.DRAFT) or not w.host_id:
        return ""
    if (found := await _look(rt, w, w.host_id)) is None:
        return ""
    if not _lacks(w):
        kept = found.get("kept_closed") or []
        return kept_text(host, w, kept) if kept else ""
    missing = _missing(w)
    if w.opens is None:
        inside = (
            tr("it cannot resolve names or reach the internet")
            if missing.out
            else tr("it cannot resolve names")
        )
    else:
        inside = tr("it cannot reach the internet") if missing.out else ""
    said = {"host": host, "name": w.name, "ports": _ports(w, missing.ports)}
    if inside and missing.ports:
        return tr(
            "ufw on {host} keeps {name} shut in, unless rules of your own say otherwise: "
            "{inside}, and other computers do not reach these ports: {ports}.",
            inside=inside,
            **said,
        )
    if inside:
        return tr(
            "ufw on {host} keeps {name} shut in, unless rules of your own say otherwise: {inside}.",
            inside=inside,
            **said,
        )
    return tr(
        "ufw on {host} keeps {name} shut in, unless rules of your own say otherwise: other "
        "computers do not reach these ports: {ports}.",
        **said,
    )


async def notice(rt: Runtime, w: Workload, host: str) -> dict[str, Any]:
    """For the application's page: what does not work, and whether the one job of its host
    has anything to open for it. A host that is slow to answer says nothing: unknown."""
    try:
        said = await asyncio.wait_for(closed(rt, w, host), NOTICE_WAIT_S)
    except TimeoutError:
        said = ""
    return {"closed": said, "open": bool(said) and _lacks(w)}
