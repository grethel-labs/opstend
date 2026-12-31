"""Why something failed, found without a model: facts with where they come from, causes
ranked by how much the facts show, and the next step a person can take.

It only reads what is given to it and starts nothing. A line of a log helps to name a
cause and is never repeated: what leaves here is OpsTend's own sentences, names and the
job's own error.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

from opstend.builder.causes import Cause, Kind
from opstend.core.jobs import Job, JobState, Step, StepState
from opstend.i18n import render, tr, trn
from opstend.workloads.backends import traits_of
from opstend.zorec.commands import redact

RECENT = timedelta(days=7)  # changes this long before the failure are told
AROUND = 3600  # seconds around the failure in which ended memory belongs to it
ERROR_CHARS = 300
TITLE_CHARS = 100  # a step's title is its whole preview text
FULL = 0.9  # nearly full: what is kept back for root never counts as used
ROOM = 0.8  # below this much the disk of the machine is not what ran out
JUST = timedelta(minutes=15)  # a restart this short ago is the case at hand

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


# OpsTend's own messages about a taken port, known by their key: the workload manager's
# and the port check's. A test builds both with the code that writes them.
_OWN_PORT = (
    "{step}: port {port} on {address} is not free. Already listening there: {program}. "
    "Choose another host, or give what listens there another port or one address only, "
    "then try again.",
    "port {port} is used by {name}",
)

# What only a step's own error says: a log with these words means something else.
_STEP_SIGNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("registry_limit", SURE, re.compile(r"(?i)toomanyrequests|reached your (pull )?rate limit")),
    (
        "image_unavailable",
        LIKELY,
        re.compile(r"(?i)manifest unknown|requested access to the resource is denied"),
    ),
)


# Own next steps for these two: the builder's promise a retry of its own, and its memory
# step a limit a person cannot change for an installed application.
def _free_memory() -> str:
    return tr("Free memory on the host, or run the application on a host with more memory")


def _free_space() -> str:
    return tr("Free space on the host, or move the application to a host with more free space")


def _sentences(kind: str, where: str, disk: float | None = None, port: str = "") -> tuple[str, str]:
    """What a sign means and what to do about it; `where`: what met it; `disk`: how much
    of the machine's disk is used today."""
    if kind == "file_watchers":
        return (
            tr(
                "{where} may not watch more files: the limit of the machine is used up", where=where
            ),
            tr("Raise fs.inotify.max_user_watches on the machine, then try again"),
        )
    if kind == "disk_full" and disk is not None and disk < ROOM:
        return (
            tr(
                "{where} found no space left. The machine's disk has room today, so it may "
                "be a smaller store of the application, not the disk of the machine",
                where=where,
            ),
            tr("Look at the size of the application's volumes and of /tmp, then try again"),
        )
    if kind == "registry_limit":
        return (
            tr("The image registry lets this address download no more for now"),
            tr("Wait some hours, then try again"),
        )
    if kind == "image_unavailable":
        return (
            tr("The registry does not hand out an image that was asked for"),
            tr("Check the name and version of the image"),
        )
    if kind == "secrets_sealed":
        return (
            tr("The secret store is sealed, so {where} could not read its secrets", where=where),
            tr("Unseal the secret store under Settings, Secrets, then try again"),
        )
    if kind == "certificate":
        return (
            tr("A certificate that {where} met is expired or not yet valid", where=where),
            tr("Check the date of the machine and the certificate it names, then try again"),
        )
    if kind == "port_in_use":
        return (
            tr("Port {port}, which {where} needs, is already taken", port=port, where=where)
            if port
            else tr("A port that {where} needs is already taken on the machine", where=where),
            tr(
                "Stop what holds the port, choose another port in the application's settings, "
                "or choose another host for the application"
            ),
        )
    if kind == "name_resolution":
        return (
            tr("{where} could not look up a name (DNS)", where=where),
            tr("Check the machine's name server, then try again"),
        )
    if kind == "unreachable":
        return (
            tr("{where} could not reach another machine over the network", where=where),
            tr("Check that the other side is up and the firewall allows it"),
        )
    return tr("The disk is full: {service} could not write", service=where), _free_space()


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
    subject: str = "",
) -> dict[str, Any]:
    """What is known about `job`. `subject`: the application it works on, by name. `others`: jobs to compare with; `host`: the machine it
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
        where = subject or _short(job.stored_text("title"), TITLE_CHARS)
        _from_error(found, where, step, told, isinstance(trial, dict), disk)
    if failed:
        _earlier(found, job, step, others)
    _changes(found, job, others)
    ident = job.target.removeprefix("workload/")
    trial = step.output.get("trial") if step else None
    tried = trial.get("containers") or [] if isinstance(trial, dict) else []
    names = {f"{ident}-{c.get('service')}" for c in tried if isinstance(c, dict)}
    _memory(found, memory, when, ident, names)
    _weigh_disk(found, disk, _host(found, host, not_checked))
    _incidents(found, {job.target}, incidents)
    target = {
        "kind": "job",
        "id": job.id,
        "title": job.stored_text("title"),
        "state": job.state,
        "href": _href(job),
    }
    if not failed:
        return _result(found, target, not_checked, tr("This job did not fail."))
    return _result(
        found,
        target,
        not_checked,
        tr("No cause found: nothing that was looked at explains the failure."),
    )


def _result(
    found: _Found, target: dict[str, Any], not_checked: list[str], otherwise: str
) -> dict[str, Any]:
    """The diagnosis: the surest cause says what it is, else `otherwise`."""
    found.causes.sort(key=lambda c: _ORDER[c["certainty"]])
    return {
        "target": target,
        "summary": found.causes[0]["text"] if found.causes else otherwise,
        "causes": found.causes,
        "facts": found.facts,
        "not_checked": not_checked,
    }


def application(
    app: dict[str, Any],
    *,
    services: Sequence[dict[str, Any]] = (),
    host: dict[str, Any] | None = None,
    failed: Sequence[dict[str, Any]] = (),
    dependencies: Sequence[dict[str, Any]] = (),
    publications: Sequence[tuple[str, str]] = (),
    incidents: Sequence[dict[str, Any]] = (),
    memory: Sequence[dict[str, Any]] = (),
    units: dict[str, dict[str, Any]] | None = None,
    logs: dict[str, str] | None = None,
    no_look: str = "",
    with_lines: bool = False,
) -> dict[str, Any]:
    """What is known about an application. `failed`: the diagnoses of its last failed
    jobs, newest first; `units` and `logs`: what its containers are and printed just now,
    None when nobody looked (`no_look`: why)."""
    found = _Found()
    not_checked: list[str] = []
    href = f"#/apps/{app['id']}"
    name = str(app.get("name") or app["id"])
    state = found.fact(
        tr("{name} is {state}", name=name, state=str(app.get("state") or "")), href=href
    )
    for host_id, why in (app.get("recovery_failed") or {}).items():
        fact = found.fact(
            tr(
                "Starting {name} again on {host} did not work. The error message says: “{reason}”",
                name=name,
                host=host_id,
                reason=_short(str(why)),
            ),
            href=href,
        )
        found.cause(
            "recovery_failed",
            LIKELY,
            tr("{name} could not be started on another machine", name=name),
            tr("Read the reason, fix it, then start the application again"),
            fact,
        )
    for service in services:
        if service.get("health") in ("warning", "critical"):
            found.fact(
                tr(
                    "The check of {service} does not pass. It reports: “{detail}”",
                    service=str(service.get("name") or service.get("id") or ""),
                    detail=_short(service.get("detail") or ""),
                ),
                href=href,
                current=True,
            )
    _from_outside(found, not_checked, app, name, services, href)
    _from_way_out(found, app, name, incidents, href)
    _units(found, name, units, logs or {}, href)
    if units is None:
        not_checked.append(
            no_look
            or tr(
                "Whether its containers run right now was not looked at: that needs the "
                "role operator or more."
            )
        )
    else:
        if not with_lines:
            not_checked.append(
                tr(
                    "Lines of logs are not repeated here; an administrator sees them in the web "
                    "app."
                )
            )
    for need in dependencies:
        if need.get("text") and need.get("required"):
            fact = found.fact(
                tr(
                    "It needs the {service} service: {reason}",
                    service=need.get("title", ""),
                    reason=need["text"],
                ),
                href=href,
            )
            found.cause(
                "dependency",
                LIKELY,
                tr("A service that {name} needs is not there", name=name),
                tr("Look after that service first"),
                fact,
            )
    for hostname, published in publications:
        found.fact(
            tr("Public entry {hostname}: {state}", hostname=hostname, state=published), href=href
        )
    for last in failed[:3]:
        fact = found.fact(
            tr(
                "Failed job “{title}”: {cause}",
                title=last["target"]["title"],
                cause=last["summary"],
            ),
            href=last["target"]["href"],
        )
        if last["causes"] and app.get("state") == "failed":
            top = last["causes"][0]
            certainty = LIKELY if top["certainty"] == SURE else top["certainty"]
            found.cause(top["kind"], certainty, top["text"], top["next_step"], fact)
    names = {f"{app['id']}-{x.get('name')}" for x in app.get("services") or []}
    well = app.get("state") == "running" and not any(
        s.get("health") in ("warning", "critical") for s in services
    )
    # Without a look at its units, one that runs well has nothing for a kill to explain.
    if units is not None or not well:
        _memory_now(found, memory, str(app["id"]), names, units or {})
    else:
        _memory_now(found, memory)
    _host(found, host, not_checked, judge=True)
    _incidents(found, {f"workload/{app['id']}", *(str(s.get("id")) for s in services)}, incidents)
    if app.get("state") == "failed":
        found.cause(
            "failed",
            OPEN,
            tr("{name} is marked as failed; why is not known", name=name),
            tr("Look at its last jobs"),
            state,
        )
        if len(found.causes) > 1:
            found.causes = [c for c in found.causes if c["kind"] != "failed"]
    _chosen_memory(found, app, memory, href)
    target = {"kind": "application", "id": app["id"], "title": name, "href": href}
    return _result(
        found,
        target,
        not_checked,
        tr("Nothing that was looked at shows a problem.")
        if well
        else tr("No cause found: nothing that was looked at explains it."),
    )


def _only_its_server(app: dict[str, Any], port: dict[str, Any]) -> bool:
    """Whether a machine with an address of its own was asked by nobody but the server it
    runs on, which gets to it without the network in between."""
    guest = app.get("guest") or {}
    return not guest.get("forwarded") and port.get("by") == [guest.get("server")]


def _behind_a_forwarder(app: dict[str, Any]) -> bool:
    """Whether a forwarder takes the connections to its published ports, so that an answer
    does not show the application: its server passes them on to its machine, it runs in
    containers of the virtualisation, or it has no full way out."""
    traits = traits_of(str(app.get("runtime") or ""))
    return (
        bool((app.get("guest") or {}).get("forwarded"))
        or not (traits.shares_host_ports or traits.own_machine)
        or str((app.get("network") or {}).get("egress") or "") != "internet"
    )


def _from_outside(
    found: _Found,
    not_checked: list[str],
    app: dict[str, Any],
    name: str,
    services: Sequence[dict[str, Any]],
    href: str,
) -> None:
    """What other computers saw of its published ports (`selfmanage.outside_view`)."""
    offered = {
        str(p.get("protocol") or "tcp")
        for x in app.get("services") or []
        for p in x.get("ports") or []
        if p.get("exposure") in ("lan", "public")
    }
    if "udp" in offered:
        not_checked.append(tr("Ports with UDP are not checked from outside."))
    seen = {a: port for s in services for a, port in (s.get("outside") or {}).items()}
    if "tcp" in offered and not seen and app.get("state") == "running":
        not_checked.append(
            tr("Whether {name} answers from outside its computer was not checked.", name=name)
        )
    for address, port in sorted(seen.items()):
        if port["state"] == "restricted":
            not_checked.append(
                tr(
                    "{address} was not checked: only certain addresses may open it.",
                    address=address,
                )
            )
        elif port["state"] == "unsure":
            not_checked.append(
                tr(
                    "{address} was not checked: a firewall of the virtualisation may stand "
                    "before the machine, and OpsTend cannot tell who may open it.",
                    address=address,
                )
            )
        elif port["state"] == "open" and _only_its_server(app, port):
            not_checked.append(
                tr(
                    "{address} was asked only by the server its machine runs on; whether your "
                    "network reaches it was not checked.",
                    address=address,
                )
            )
        elif port["state"] == "open" and _behind_a_forwarder(app):
            not_checked.append(
                tr(
                    "{address}: what answers there is the forwarder that passes the port on. "
                    "Whether {name} answers behind it could not be seen from outside.",
                    address=address,
                    name=name,
                )
            )
        elif port["state"] == "closed":
            fact = found.fact(
                tr("{address} does not answer from another computer", address=address),
                href=href,
                current=True,
            )
            found.cause(
                "unreachable_outside",
                LIKELY,
                tr("{name} cannot be reached at {address}", name=name, address=address),
                tr("Check the firewall of its computer and the network in between"),
                fact,
            )


def _from_way_out(
    found: _Found,
    app: dict[str, Any],
    name: str,
    incidents: Sequence[dict[str, Any]],
    href: str,
) -> None:
    """Nothing gets out of its computer (`selfmanage.way_out`), and it sends something."""
    if str((app.get("network") or {}).get("egress") or "none") == "none":
        return
    for incident in incidents:
        if incident.get("id") != f"way_out:{app.get('host_id')}":
            continue
        fact = found.fact(str(incident.get("detail") or ""), href=href, current=True)
        found.cause(
            "no_way_out",
            LIKELY,
            tr("Nothing gets out of {name}: its computer lets nothing through", name=name),
            tr("Look after the connection of its computer"),
            fact,
        )


def _chosen_memory(
    found: _Found, app: dict[str, Any], events: Sequence[dict[str, Any]], href: str
) -> None:
    """Out of memory with a limit a person chose (#1225): that choice, and the way back."""
    defaults = {
        str(s.get("name")): s.get("memory_mb")
        for s in (app.get("definition") or {}).get("services") or []
    }
    for service, mb in (app.get("memory") or {}).items():
        suggested = defaults.get(service)
        if not suggested or suggested <= mb:
            continue
        # A process killed inside a container that was started again says nothing of it;
        # the machine's record of what it ended does.
        unit = f"{app['id']}-{service}"
        since = datetime.now(UTC) - timedelta(days=1)
        if any(
            (e.get("of") or {}).get("name") == unit and e.get("at", 0) >= since.timestamp()
            for e in events
        ):
            found.cause(
                Kind.OUT_OF_MEMORY,
                LIKELY,
                tr("{unit} reached its memory limit in its last run", unit=unit),
                _free_memory(),
                found.fact(tr("The machine ended a program of {unit}", unit=unit), current=True),
            )
        ran_out = [c for c in found.causes if c["kind"] == Kind.OUT_OF_MEMORY]
        if not ran_out:
            continue
        said = {"service": service, "chosen": mb, "suggested": suggested}
        ran_out[0]["evidence"].append(
            found.fact(
                tr("A person set the memory of {service} to {chosen} MB; the application "
                   "suggests {suggested} MB", **said),
                href=href,
                current=True,
            )
        )  # fmt: skip
        ran_out[0]["next_step"] = tr(
            "Set the memory of {service} back to {suggested} MB on the application's page", **said
        )


def _started_at(started: str) -> datetime | None:
    try:  # as Podman writes it: "2026-12-30 02:11:16.123456789 +0000 UTC"
        day, clock, zone = started.split()[:3]
        return datetime.strptime(f"{day} {clock[:8]} {zone}", "%Y-%m-%d %H:%M:%S %z")
    except ValueError:
        return None


def _just_started(started: str) -> bool:
    """Whether this run began a moment ago; a time that cannot be read is not that."""
    at = _started_at(started)
    return at is not None and datetime.now(UTC) - at < JUST


def _units(
    found: _Found,
    name: str,
    units: dict[str, dict[str, Any]] | None,
    logs: dict[str, str],
    href: str,
) -> None:
    for unit, is_now in (units or {}).items():
        if is_now.get("running") and not is_now.get("restarts"):
            continue
        said = {
            "unit": unit,
            "status": str(is_now.get("status") or ""),
            "count": is_now.get("restarts", 0),
        }
        if is_now.get("running"):
            sentence = tr("Right now {unit} is {status}, restarts: {count}", **said)
        elif is_now.get("exit_code") is None:
            sentence = tr(
                "Right now {unit} is {status}, exit code not known, restarts: {count}", **said
            )
        else:
            sentence = tr(
                "Right now {unit} is {status}, exit code {code}, restarts: {count}",
                code=is_now["exit_code"],
                **said,
            )
        fact = found.fact(sentence, href=href, current=True)
        # Restarts counted some day say nothing about now, and neither does an old log.
        if is_now.get("running") and not _just_started(str(is_now.get("started") or "")):
            continue
        out_of_memory = bool(is_now.get("out_of_memory"))
        if out_of_memory:  # reached, which is not to say that this alone ended it
            found.cause(
                Kind.OUT_OF_MEMORY,
                LIKELY,
                tr("{unit} reached its memory limit in its last run", unit=unit),
                _free_memory(),
                fact,
            )
        signs = [s for s in _SIGNS if s[2].search(logs.get(unit, ""))]
        for kind, _certainty, _pattern in signs:
            text, next_step = _sentences(kind, unit)
            found.cause(kind, LIKELY, text, next_step, fact)
        if not signs and not out_of_memory and not is_now.get("running"):
            found.cause(
                "stopped",
                LIKELY,
                tr("{unit} of {name} is not running", unit=unit, name=name),
                tr("Start the application again, or look at its log"),
                fact,
            )


def machine(
    host: dict[str, Any],
    *,
    failed: Sequence[dict[str, Any]] = (),
    incidents: Sequence[dict[str, Any]] = (),
    memory: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """What is known about a machine, from what it last reported."""
    found = _Found()
    not_checked: list[str] = []
    ident, name = str(host.get("id")), str(host.get("shown_name") or host.get("id"))
    href = f"#/object/{quote(ident, safe=':')}"
    _host(found, host, not_checked, judge=True, always=True)
    if host.get("health") == "unknown":
        fact = found.fact(tr("{host} does not report", host=name), href=href, current=True)
        found.cause(
            "host_silent",
            LIKELY,
            tr("{host} does not report", host=name),
            tr("Check that the machine is on and that OpsTend can reach it"),
            fact,
        )
    if host.get("update_problem"):
        found.fact(tr("The list of updates of {host} may be incomplete", host=name), href=href)
    if host.get("needs_reboot"):
        found.fact(tr("{host} waits for a restart to finish an update", host=name), href=href)
    for last in failed[:3]:
        found.fact(
            tr(
                "Failed job “{title}”: {cause}",
                title=last["target"]["title"],
                cause=last["summary"],
            ),
            href=last["target"]["href"],
        )
    _memory_now(found, memory)
    _incidents(found, {ident, f"host/{ident}"}, incidents)
    target = {"kind": "host", "id": ident, "title": name, "href": href}
    return _result(found, target, not_checked, tr("Nothing that was looked at shows a problem."))


def plain_service(
    service: dict[str, Any], *, incidents: Sequence[dict[str, Any]] = ()
) -> dict[str, Any]:
    """A service that is no application of OpsTend's: what its last check said."""
    found = _Found()
    ident, name = str(service.get("id")), str(service.get("name") or service.get("id"))
    href = f"#/object/{quote(ident, safe=':')}"
    bad = service.get("health") in ("warning", "critical")
    fact = found.fact(
        tr(
            "The check of {service} does not pass. It reports: “{detail}”",
            service=name,
            detail=_short(service.get("detail") or ""),
        )
        if bad
        else tr("{service} passes its checks", service=name)
        if service.get("health") == "ok"
        else tr("{service} has not been checked", service=name),
        href=href,
        current=True,
    )
    if bad:
        found.cause(
            "check_failed",
            OPEN,
            tr("{service} does not pass its check; why is not known", service=name),
            tr("Look at the service on its machine"),
            fact,
        )
    _incidents(found, {ident, f"service/{ident}"}, incidents)
    target = {"kind": "service", "id": ident, "title": name, "href": href}
    return _result(
        found,
        target,
        [tr("Its machine and its log were not looked at.")],
        tr("Nothing that was looked at shows a problem."),
    )


def _incidents(found: _Found, targets: set[str], incidents: Sequence[dict[str, Any]]) -> None:
    for incident in incidents:
        if incident.get("target") in targets and incident.get("state") != "resolved":
            found.fact(tr("Open incident: {title}", title=incident.get("title", "")), href="#/")


def _memory_now(
    found: _Found,
    events: Sequence[dict[str, Any]],
    ident: str = "",
    names: Collection[str] = (),
    units: dict[str, dict[str, Any]] | None = None,
) -> None:
    """What a machine last ended for lack of memory; a cause only when it was the
    application itself, lately, and the unit has not run again since."""
    since = datetime.now(UTC) - RECENT
    last = sorted(
        (e for e in events if isinstance(e.get("at"), int)),
        key=lambda e: (not _ours(e, ident, names), -e["at"]),
    )
    for event in last[:2]:
        at = datetime.fromtimestamp(event["at"], tz=UTC)
        fact = found.fact(
            tr(
                "The machine ended {name} because memory ran short",
                name=event.get("name") or tr("a process"),
            ),
            at=at,
        )
        unit = (units or {}).get(str((event.get("of") or {}).get("name"))) or {}
        began = _started_at(str(unit.get("started") or ""))
        if at >= since and _ours(event, ident, names) and not (began and began > at):
            _short_of_memory(found, fact, True)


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
                code=c["exit"],
                count=c.get("restarts", 0),
            )
            if "exit" in c  # not of a Proxmox container
            else tr(
                "On the copy, {service} is {status}, exit code not known",
                service=service,
                status=str(c.get("status") or ""),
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
            found.cause(oom.kind, SURE, oom.text(), _free_memory(), states[service])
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


def _own_port(meta: Any) -> str:
    """The port named by one of OpsTend's own messages anywhere within a stored text."""
    if isinstance(meta, dict):
        if meta.get("t") in _OWN_PORT:
            return str(meta.get("p", {}).get("port", ""))
        meta = list(meta.values())
    if isinstance(meta, list):
        return next(filter(None, map(_own_port, meta)), "")
    return ""


def _from_error(
    found: _Found, where: str, step: Step, fact: str, tried: bool, disk: float | None
) -> None:
    meta = step.i18n.get("error")
    # OpsTend's own sentences are read in English, whoever caused them.
    error = render(meta, "en") if meta else step.error or ""
    if port := _own_port(meta):
        text, next_step = _sentences("port_in_use", where, port=port)
        found.cause("port_in_use", SURE, text, next_step, fact)
    for kind, certainty, pattern in (*_STEP_SIGNS, *_SIGNS):
        if pattern.search(error):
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
            "The same step failed {count} time before",
            "The same step failed {count} times before",
            count=len(same),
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
                "Changed before this job: {title}",
                title=_short(other.stored_text("title")),
            ),
            at=other.updated_at,
            href=_href(other),
        )


def _disk_share(host: dict[str, Any] | None) -> float | None:
    size = ((host or {}).get("capacity") or {}).get("disk_gb")
    used = ((host or {}).get("usage") or {}).get("disk_gb")
    return used / size if size and used is not None else None


def _weigh_disk(found: _Found, disk: float | None, fact: str) -> None:
    """ "No space" is sure once the disk of the machine shows it as well."""
    if disk is None or disk < FULL:
        return
    for cause in found.causes:
        if cause["kind"] == "disk_full":
            cause["certainty"] = SURE
            if fact not in cause["evidence"]:
                cause["evidence"].append(fact)


def _told(found: _Found, kind: str, used: float, size: float, always: bool) -> bool:
    """A value of the machine is told when it is high, when a cause speaks of it, or when
    the machine itself is asked about; a harmless one only leads to guesses."""
    return always or used >= size * ROOM or any(c["kind"] == kind for c in found.causes)


def _host(
    found: _Found,
    host: dict[str, Any] | None,
    not_checked: list[str],
    judge: bool = False,
    always: bool = False,
) -> str:
    """The machine as it is now, which need not be as it was then; returns the fact
    about its disk. `judge`: the question is about now, so a full disk is a cause."""
    if not host:
        not_checked.append(tr("No machine of this job is known, so none was looked at."))
        return ""
    disk_fact = ""
    name = str(host.get("shown_name") or host.get("id") or "")
    href = f"#/object/{quote(str(host.get('id')), safe=':')}"
    size, used = host.get("capacity") or {}, host.get("usage") or {}
    if (
        size.get("disk_gb")
        and used.get("disk_gb") is not None
        and _told(found, "disk_full", used["disk_gb"], size["disk_gb"], always)
    ):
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
        if judge and used["disk_gb"] >= size["disk_gb"] * FULL:
            found.cause(
                "disk_full",
                LIKELY,
                tr("The disk of {host} is nearly full", host=name),
                tr("Free space on the host"),
                disk_fact,
            )
    if (
        size.get("memory_mb")
        and used.get("memory_mb") is not None
        and _told(found, "out_of_memory", used["memory_mb"], size["memory_mb"], always)
    ):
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


def _ours(event: dict[str, Any], ident: str, names: Collection[str]) -> bool:
    """Whether what was ended belongs to the application (memory_guard.events)."""
    of = event.get("of") or {}
    return bool(ident) and (
        of.get("app") == ident or (of.get("kind") == "container" and of.get("name") in names)
    )


def _short_of_memory(found: _Found, fact: str, ours: bool) -> None:
    if ours:
        found.cause(
            "out_of_memory",
            LIKELY,
            tr("The application was probably stopped because memory ran short"),
            _free_memory(),
            fact,
        )
    else:
        found.cause(
            "out_of_memory",
            OPEN,
            tr("The machine ran short of memory; whether that stopped it is not known"),
            tr("Look at what was ended and how much memory the machine has"),
            fact,
        )


def _memory(
    found: _Found,
    events: Sequence[dict[str, Any]],
    when: datetime,
    ident: str,
    names: Collection[str],
) -> None:
    """What the machine ended for lack of memory around the failure."""
    at = when.timestamp()
    near = [e for e in events if isinstance(e.get("at"), int) and abs(e["at"] - at) <= AROUND]
    for event in sorted(near, key=lambda e: not _ours(e, ident, names))[:3]:
        fact = found.fact(
            tr(
                "The machine ended {name} around then because memory ran short",
                name=event.get("name") or tr("a process"),
            ),
            at=datetime.fromtimestamp(event["at"], tz=when.tzinfo),
        )
        ours = _ours(event, ident, names)
        # Another one that reached only its own limit says nothing about this one.
        if ours or not event.get("limit"):
            _short_of_memory(found, fact, ours)
