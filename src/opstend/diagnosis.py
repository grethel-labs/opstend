"""Why something failed, found without a model: facts with where they come from, causes
ranked by how much the facts show, and the next step a person can take.

It only reads what is given to it and starts nothing. A line of a log helps to name a
cause and is never repeated: what leaves here is OpsTend's own sentences, names and the
job's own error.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from opstend.builder.causes import Cause, Kind
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.i18n import tr, trn
from opstend.zorec.commands import redact

RECENT = timedelta(days=7)  # changes this long before the failure are told
AROUND = 3600  # seconds around the failure in which ended memory belongs to it
ERROR_CHARS = 300
TITLE_CHARS = 100  # a step's title is its whole preview text
FULL = 0.95  # this much of a disk used is nearly full
ROOM = 0.8  # below this much the disk of the machine is not what ran out

SURE, LIKELY, OPEN = "sure", "likely", "open"
_ORDER = {SURE: 0, LIKELY: 1, OPEN: 2}
_FAILED = (JobState.FAILED, JobState.ROLLED_BACK)

# What a line says, in the order in which one explains another.
_SIGNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "file_watchers",
        LIKELY,
        re.compile(r"(?i)limit for number of file watchers|inotify\w*[^\n]*no space left"),
    ),
    # "No space" also comes from a small /tmp or a volume with a limit: a line alone is
    # not sure, the disk of the machine has to show it as well.
    (
        "disk_full",
        LIKELY,
        re.compile(
            r"(?im)^(?![^\n]*(?:inotify|file watchers))[^\n]*"
            r"(?:no space left on device|\bENOSPC\b|disk (is )?full)"
        ),
    ),
    ("secrets_sealed", LIKELY, re.compile(r"(?i)(vault|openbao) is sealed")),
    (
        "certificate",
        LIKELY,
        re.compile(r"(?i)certificate (has expired|is not yet valid)|CERTIFICATE_VERIFY_FAILED"),
    ),
    ("port_in_use", LIKELY, re.compile(r"(?i)address already in use|port is already allocated")),
    (
        "name_resolution",
        LIKELY,
        re.compile(
            r"(?i)temporary failure in name resolution|could not resolve|no such host|"
            r"name or service not known"
        ),
    ),
    (
        "unreachable",
        LIKELY,
        re.compile(r"(?i)no route to host|network is unreachable|connection timed out"),
    ),
)


def _sentences(kind: str, where: str, disk: float | None = None) -> tuple[str, str]:
    """What a sign means and what to do about it; `where`: the service or the step;
    `disk`: how much of the machine's disk is used today."""
    if kind == "file_watchers":
        return (
            tr(
                "{where} may not watch more files: the limit of the machine is used up", where=where
            ),
            tr("Raise fs.inotify.max_user_watches on the machine, then run the job again"),
        )
    if kind == "disk_full" and disk is not None and disk < ROOM:
        return (
            tr(
                "{where} found no space left. The machine's disk has room today, so it may "
                "be a smaller store of the application, not the disk of the machine",
                where=where,
            ),
            tr("Look at the size of the application's volumes and of /tmp, then run it again"),
        )
    if kind == "secrets_sealed":
        return (
            tr("The secret store is sealed, so {where} could not read its secrets", where=where),
            tr("Unseal the secret store, then run the job again"),
        )
    if kind == "certificate":
        return (
            tr("A certificate that {where} met is expired or not yet valid", where=where),
            tr("Check the date of the machine and the certificate it names, then run it again"),
        )
    if kind == "port_in_use":
        return (
            tr("A port that {where} needs is already taken on the machine", where=where),
            tr("Stop what holds the port, or give the application another one"),
        )
    if kind == "name_resolution":
        return (
            tr("{where} could not look up a name (DNS)", where=where),
            tr("Check the machine's name server, then run the job again"),
        )
    if kind == "unreachable":
        return (
            tr("{where} could not reach another machine over the network", where=where),
            tr("Check that the other side is up and the firewall allows it"),
        )
    cause = Cause(Kind.DISK_FULL, where)
    return tr("The disk is full: {service} could not write", service=where), cause.next_step()


class _Found:
    def __init__(self) -> None:
        self.facts: list[dict[str, Any]] = []
        self.causes: list[dict[str, Any]] = []

    def fact(
        self, text: str, *, at: datetime | None = None, href: str = "", current: bool = False
    ) -> str:
        ident = f"F{len(self.facts) + 1}"
        entry: dict[str, Any] = {"id": ident, "text": text}
        if at:
            entry["at"] = at.isoformat()
        if href:
            entry["href"] = href
        if current:
            entry["current"] = True
        self.facts.append(entry)
        return ident

    def cause(
        self, kind: str, certainty: str, text: str, next_step: str, fact: str, tool: str = ""
    ) -> None:
        for known in self.causes:
            if known["kind"] == kind:
                if fact not in known["evidence"]:
                    known["evidence"].append(fact)
                return
        entry: dict[str, Any] = {
            "kind": kind,
            "certainty": certainty,
            "text": text,
            "next_step": next_step,
            "evidence": [fact],
        }
        if tool:
            entry["tool"] = tool
        self.causes.append(entry)


def _short(text: str, limit: int = ERROR_CHARS) -> str:
    """A job's own text without secrets, bounded; unchanged it keeps its translation."""
    clean = redact(text)
    if clean == text and len(text) <= limit:
        return text
    return clean if len(clean) <= limit else f"{clean[:limit]}…"


def _day(at: datetime) -> str:
    return at.strftime("%Y-%m-%d %H:%M UTC")


def _href(job: Job) -> str:
    return f"#/jobs/{job.id}"


def _failed_step(job: Job) -> Step | None:
    return next((s for s in job.steps if s.state == StepState.FAILED or s.error), None)


def job(
    job: Job,
    *,
    others: Sequence[Job] = (),
    host: dict[str, Any] | None = None,
    memory: Sequence[dict[str, Any]] = (),
    incidents: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """What is known about `job`. `others`: jobs to compare with; `host`: the machine it
    worked on; `memory`: what that machine ended for lack of memory; `incidents`: what
    self-management is dealing with."""
    found = _Found()
    not_checked: list[str] = []
    failed = job.state in _FAILED
    step = _failed_step(job)
    when = (step and step.finished_at) or job.updated_at
    disk = _disk_share(host)
    if failed and step:
        told = found.fact(
            tr(
                "The step “{step}” failed. Its own error message says: “{error}”",
                step=_short(step.stored_text("title") or step.action, TITLE_CHARS),
                error=_short(step.stored_text("error")) if step.error else tr("no error was kept"),
            ),
            at=when,
            href=_href(job),
        )
        trial = step.output.get("trial")
        if isinstance(trial, dict):
            _from_trial(found, job, trial, disk)
        else:
            not_checked.append(
                tr("This job kept no log of the application, so no log was looked at.")
            )
        _from_error(found, job, step, told, isinstance(trial, dict), disk)
    if failed:
        _earlier(found, job, step, others)
    _changes(found, job, others)
    disk_fact = _host(found, host, not_checked)
    if disk is not None and disk >= FULL:
        for cause in found.causes:
            if cause["kind"] == "disk_full":
                cause["certainty"] = SURE
                cause["evidence"].append(disk_fact)
    _memory(found, memory, when)
    for incident in incidents:
        if incident.get("target") == job.target and incident.get("state") != "resolved":
            found.fact(tr("Open incident: {title}", title=incident.get("title", "")), href="#/")
    found.causes.sort(key=lambda c: _ORDER[c["certainty"]])
    if not failed:
        summary = tr("This job did not fail.")
    elif found.causes:
        summary = found.causes[0]["text"]
    else:
        summary = tr("No cause found: nothing that was looked at explains the failure.")
    return {
        "target": {
            "kind": "job",
            "id": job.id,
            "title": job.stored_text("title"),
            "state": job.state,
            "href": _href(job),
        },
        "summary": summary,
        "causes": found.causes,
        "facts": found.facts,
        "not_checked": not_checked,
    }


def _from_trial(found: _Found, job: Job, trial: dict[str, Any], disk: float | None) -> None:
    """The copy a change was tried on: the state of its containers and, unquoted, what
    their logs say."""
    containers = [c for c in trial.get("containers") or [] if isinstance(c, dict)]
    states: dict[str, str] = {}
    for c in containers:
        service = str(c.get("service") or "")
        states[service] = found.fact(
            tr(
                "On the copy, {service} is {status}, exit code {code}, restarts {count}",
                service=service,
                status=str(c.get("status") or ""),
                code=c.get("exit", 0),
                count=c.get("restarts", 0),
            ),
            href=_href(job),
        )
    kept = trial.get("cause") if isinstance(trial.get("cause"), dict) else None
    cause = Cause.from_dict(kept) if kept else None
    if cause and cause.kind == Kind.HOST_REFUSED:
        fact = states.get("egress") or found.fact(
            tr("The way out of the copy refused {hosts}", hosts=", ".join(cause.hosts)),
            href=_href(job),
        )
        found.cause(
            cause.kind, SURE, cause.text(), cause.next_step(), fact, "prepare_application_egress"
        )
    for c in containers:
        service = str(c.get("service") or "")
        if c.get("oom"):
            oom = Cause(Kind.OUT_OF_MEMORY, service, limit_mb=c.get("memory_mb"))
            found.cause(oom.kind, SURE, oom.text(), oom.next_step(), states[service])
    if cause and cause.kind == Kind.SOCKETS_REFUSED and cause.service in states:
        found.cause(
            cause.kind,
            SURE,
            tr(
                "{service} may not open network sockets: the host's security rules refuse them",
                service=cause.service,
            ),
            cause.next_step(),
            states[cause.service],
        )
    for c in containers:
        service = str(c.get("service") or "")
        if service == "egress":
            continue
        for kind, certainty, pattern in _SIGNS:
            if pattern.search(str(c.get("log") or "")):
                text, next_step = _sentences(kind, service, disk)
                found.cause(kind, certainty, text, next_step, states[service])
    stopped = [
        c
        for c in containers
        if c.get("service") != "egress" and c.get("status") in ("exited", "stopped", "dead")
    ]
    if stopped and not found.causes:
        service = str(stopped[0].get("service") or "")
        crash = Cause(Kind.CRASH, service)
        found.cause(
            crash.kind,
            LIKELY,
            tr("{service} stopped by itself", service=service),
            crash.next_step(),
            states[service],
        )


def _from_error(
    found: _Found, job: Job, step: Step, fact: str, tried: bool, disk: float | None
) -> None:
    error = step.error or ""
    for kind, certainty, pattern in _SIGNS:
        if pattern.search(error):
            where = _short(job.stored_text("title"), TITLE_CHARS)
            text, next_step = _sentences(kind, where, disk)
            found.cause(kind, certainty, text, next_step, fact)
    if tried and not found.causes:
        found.cause(
            "check_failed",
            OPEN,
            tr("The application did not pass its checks; why is not known"),
            tr("Look at the checks and the log in the job"),
            fact,
        )


def _earlier(found: _Found, job: Job, step: Step | None, others: Sequence[Job]) -> None:
    if step is None:
        return
    same = [
        other
        for other in others
        if other.id != job.id
        and other.target == job.target
        and other.state in _FAILED
        and other.created_at < job.created_at
        and (before := _failed_step(other)) is not None
        and before.action == step.action
    ]
    if not same:
        return
    last = max(same, key=lambda j: j.created_at)
    found.fact(
        trn(
            "The same step failed {count} time before, most recently on {date}",
            "The same step failed {count} times before, most recently on {date}",
            count=len(same),
            date=_day(last.created_at),
        ),
        at=last.created_at,
        href=_href(last),
    )


def _changes(found: _Found, job: Job, others: Sequence[Job]) -> None:
    changed = [
        other
        for other in others
        if other.id != job.id
        and other.target == job.target
        and other.state == JobState.SUCCEEDED
        and job.created_at - RECENT <= other.updated_at <= job.created_at
    ]
    for other in sorted(changed, key=lambda j: j.updated_at, reverse=True)[:3]:
        found.fact(
            tr(
                "Changed before this job: {title} ({date})",
                title=_short(other.stored_text("title")),
                date=_day(other.updated_at),
            ),
            at=other.updated_at,
            href=_href(other),
        )


def _disk_share(host: dict[str, Any] | None) -> float | None:
    size = ((host or {}).get("capacity") or {}).get("disk_gb")
    used = ((host or {}).get("usage") or {}).get("disk_gb")
    return used / size if size and used is not None else None


def _host(found: _Found, host: dict[str, Any] | None, not_checked: list[str]) -> str:
    """The machine as it is now, which need not be as it was then; returns the fact
    about its disk."""
    if not host:
        not_checked.append(tr("No machine of this job is known, so none was looked at."))
        return ""
    disk_fact = ""
    name = str(host.get("shown_name") or host.get("id") or "")
    href = f"#/infra/host/{host.get('id')}"
    size, used = host.get("capacity") or {}, host.get("usage") or {}
    if size.get("disk_gb") and used.get("disk_gb") is not None:
        disk_fact = found.fact(
            tr(
                "Disk of {host} today: {used} of {size} GB used",
                host=name,
                used=used["disk_gb"],
                size=size["disk_gb"],
            ),
            href=href,
            current=True,
        )
    if size.get("memory_mb") and used.get("memory_mb") is not None:
        found.fact(
            tr(
                "Memory of {host} today: {used} of {size} MB used",
                host=name,
                used=used["memory_mb"],
                size=size["memory_mb"],
            ),
            href=href,
            current=True,
        )
    if host.get("health") in ("warning", "critical"):
        found.fact(
            tr("OpsTend sees a problem with {host} today", host=name), href=href, current=True
        )
    elif host.get("health") == "unknown":
        not_checked.append(tr("{host} does not report, so its values may be old.", host=name))
    return disk_fact


def _memory(found: _Found, events: Sequence[dict[str, Any]], when: datetime) -> None:
    at = when.timestamp()
    near = [e for e in events if isinstance(e.get("at"), int) and abs(e["at"] - at) <= AROUND]
    for event in near[:3]:
        found.fact(
            tr(
                "The machine ended {name} around then because memory ran short",
                name=event.get("name") or tr("a process"),
            ),
            at=datetime.fromtimestamp(event["at"], tz=when.tzinfo),
        )
