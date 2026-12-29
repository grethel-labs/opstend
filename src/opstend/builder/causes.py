"""Why a sandbox did not work, in plain words: the cause a person can act on.

A trial (`builder.trial`) reports the state of every container, the last lines of
their logs and what the outbound proxy saw. This names the cause:

* out of memory: the system stopped a container at its memory limit (`OOMKilled`);
* disk full: a container could not write;
* a refused host: the way out refused a host the application asked for;
* refused sockets: the host's security rules (AppArmor) do not let a container open a
  network socket, so the service died at start;
* a crash: a container stopped, with the line of its log that most likely says why.

Each cause has a sentence for the job and the incident, and the next step a person can
take (`Cause.next_step`). A cause also carries what it depends on (`inputs`), so that
self-management does not try the same thing again before one of them changed
(`selfmanage.known_causes`).
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.builder.trial import Outcome


class Kind(StrEnum):
    OUT_OF_MEMORY = "out_of_memory"
    DISK_FULL = "disk_full"
    HOST_REFUSED = "host_refused"
    SOCKETS_REFUSED = "sockets_refused"
    CRASH = "crash"


_TROUBLE = re.compile(r"(?i)panic|fatal|error|corrupt|denied|could not|cannot|failed")
_DISK = re.compile(
    r"(?i)no space left on device|\bENOSPC\b|disk (is )?full|database or disk is full|"
    r"not enough (free )?(disk )?space"
)
_PROXY = re.compile(r"(?i)\b403\b|forbidden|proxy|tunnel connection failed")
# What ends a program, above what its helpers then report (#1048): PostgreSQL's "FATAL:
# could not create lock file … Read-only file system" before "pg_ctl: could not start
# server". A server that is only starting or stopping says FATAL as well.
_FATAL = re.compile(r"\bFATAL\b|\bPANIC\b|^panic:|(?i:read-only file system)")
_PASSING = re.compile(r"(?i)the database system is (starting up|shutting down)")
# The last line of a Python traceback: "PermissionError: [Errno 13] Permission denied".
_RAISED = re.compile(r"^[A-Za-z_][\w.]*(Error|Exception|Exit|Interrupt|Warning)\b.*")
# A socket the kernel refused: Go ("listen tcp :80: socket: permission denied"),
# BusyBox ("socket(AF_INET,1,0): Permission denied"), Java ("SocketException: Permission
# denied"). Python says only "PermissionError" and names the socket in its traceback.
_SOCKET_REFUSED = re.compile(r"(?i)\bsocket\w*(\([^)\n]*\))?:\s*permission denied")
LINE_CHARS = 200


@dataclass
class Cause:
    kind: Kind
    service: str = ""
    line: str = ""
    limit_mb: int | None = None
    hosts: list[str] = field(default_factory=list)
    # What the cause depends on, filled in by the caller that knows the application.
    inputs: dict[str, Any] = field(default_factory=dict)

    def text(self) -> str:
        """The cause in one sentence, without the final full stop."""
        if self.kind == Kind.OUT_OF_MEMORY:
            if self.limit_mb:
                return tr(
                    "{service} ran out of memory and was stopped by the system; its limit "
                    "is {limit} MB",
                    service=self.service,
                    limit=self.limit_mb,
                )
            return tr(
                "{service} ran out of memory and was stopped by the system",
                service=self.service,
            )
        if self.kind == Kind.DISK_FULL:
            return tr(
                "The disk is full: {service} could not write ({line})",
                service=self.service,
                line=self.line,
            )
        if self.kind == Kind.HOST_REFUSED:
            return tr(
                "The way out refused {hosts}, which {service} asked for: the application "
                "may not reach it",
                hosts=", ".join(self.hosts),
                service=self.service,
            )
        if self.kind == Kind.SOCKETS_REFUSED:
            return tr(
                "{service} may not open network sockets: the host's security rules (such "
                "as AppArmor) refuse them ({line})",
                service=self.service,
                line=self.line,
            )
        return tr("{service} stopped: {line}", service=self.service, line=self.line)

    def next_step(self) -> str:
        """What a person can do about it, in one sentence, without the final full stop."""
        if self.kind == Kind.OUT_OF_MEMORY:
            return tr(
                "Give {service} more memory, or run the application on a host with more "
                "memory; OpsTend tries again once its memory limit changed",
                service=self.service,
            )
        if self.kind == Kind.DISK_FULL:
            return tr(
                "Free space on the host, or move the application to a host with more free "
                "space; OpsTend tries again once more space is free"
            )
        if self.kind == Kind.HOST_REFUSED:
            return tr(
                "Allow {hosts} for the application, or leave out what needs it; OpsTend "
                "tries again once the hosts it may reach changed",
                hosts=", ".join(self.hosts),
            )
        if self.kind == Kind.SOCKETS_REFUSED:
            return tr(
                "The host's kernel log (journalctl -k) names the rule that refused them; "
                "OpsTend tries again after OpsTend or the application's images changed, "
                "or after a day"
            )
        return tr(
            "Read the log of {service} in the job; OpsTend tries again after OpsTend or "
            "the application's images changed, or after a day",
            service=self.service,
        )

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["kind"] = str(self.kind)
        out["text"] = str(self.text())
        out["next_step"] = str(self.next_step())
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Cause | None:
        try:
            return cls(
                kind=Kind(data["kind"]),
                service=str(data.get("service") or ""),
                line=str(data.get("line") or ""),
                limit_mb=data.get("limit_mb"),
                hosts=[str(h) for h in data.get("hosts") or []],
                inputs=dict(data.get("inputs") or {}),
            )
        except (KeyError, ValueError, TypeError):
            return None


def raised(text: str) -> str | None:
    """The exception a Python program died of: the last line of its last traceback.
    Tracebacks printed while shutting down ("Exception ignored in …") are not the cause."""
    found = None
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if not line.startswith("Traceback (most recent call last)"):
            continue
        if i and lines[i - 1].startswith("Exception ignored"):
            continue
        for after in lines[i + 1 :]:
            if _RAISED.match(after):
                found = after.strip()
                break
    return found


def refused_socket(text: str) -> str | None:
    """The line saying that the kernel refused a socket, or None."""
    lines = text.splitlines()
    for line in reversed(lines):
        if _SOCKET_REFUSED.search(line):
            return line.strip()[:LINE_CHARS]
    said = raised(text)
    if said is None or not said.startswith("PermissionError"):
        return None
    # Python: the frames of the traceback that ended in it show the socket.
    end = max(i for i, line in enumerate(lines) if line.strip() == said)
    start = max(i for i, line in enumerate(lines[:end]) if line.startswith("Traceback"))
    frames = "\n".join(lines[start:end])
    return said[:LINE_CHARS] if re.search(r"\bsocket", frames) else None


def telling_line(text: str, *, trouble_only: bool = False) -> str | None:
    """The line of one log that most likely says why; with `trouble_only` only a line
    that complains, else also its last line."""
    if said := raised(text):
        return said[:LINE_CHARS]
    for line in text.splitlines():
        if _FATAL.search(line) and not _PASSING.search(line):
            return line.strip()[:LINE_CHARS]
    found = [line for line in text.splitlines() if _TROUBLE.search(line)]
    if found:
        return found[-1].strip()[:LINE_CHARS]
    if not trouble_only and (lines := text.strip().splitlines()):
        return lines[-1].strip()[:LINE_CHARS]
    return None


def _refused(outcome: Outcome) -> list[str]:
    from opstend.builder.image import proxy_log

    return proxy_log(outcome.logs.get("egress", ""))[1]


def classify(outcome: Outcome) -> Cause | None:
    """The cause of a sandbox that did not work, or None when it worked or nothing
    stopped and the logs say nothing (a check that failed)."""
    if outcome.ok:
        return None
    for c in outcome.containers:
        if c.get("oom"):
            return Cause(Kind.OUT_OF_MEMORY, _short(c), limit_mb=c.get("memory_mb"))
    # Those that stopped first: their complaint is the cause, the others' a consequence.
    order = [*outcome.failing, *(s for s in outcome.logs if s not in outcome.failing)]
    for service in order:
        for line in outcome.logs.get(service, "").splitlines():
            if _DISK.search(line):
                return Cause(Kind.DISK_FULL, service, line=line.strip()[:LINE_CHARS])
    for service in outcome.failing:
        if service != "egress" and (socket := refused_socket(outcome.logs.get(service, ""))):
            return Cause(Kind.SOCKETS_REFUSED, service, line=socket)
    refused = _refused(outcome)
    crashed = [
        (service, said)
        for service in outcome.failing
        if service != "egress" and (said := telling_line(outcome.logs.get(service, "")))
    ]
    if refused:
        # A refused host is the cause when nothing else stopped, or when what stopped
        # names it; an application that only fails to send statistics crashed for
        # another reason.
        named = [
            (service, line)
            for service, line in crashed
            if _PROXY.search(line) or any(h in line for h in refused)
        ]
        if named or not crashed:
            asked = named[0][0] if named else ""
            asked = asked or next((s for s in outcome.logs if s != "egress"), "")
            return Cause(Kind.HOST_REFUSED, asked, hosts=refused)
    if crashed:
        return Cause(Kind.CRASH, crashed[0][0], line=crashed[0][1])
    # Only the outbound proxy stopped.
    for service in outcome.failing:
        if said := telling_line(outcome.logs.get(service, "")):
            return Cause(Kind.CRASH, service, line=said)
    return None


def _short(container: dict[str, Any]) -> str:
    return str(container.get("service") or container.get("name") or "")
