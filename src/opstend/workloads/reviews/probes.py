"""Probes: trying an application the way a person would, within fixed kinds.

`http` (a GET with an expected status and text), `tcp` (a port answers), `command` (the
command of one of the adapter's own checks, never a free one), `page` (the start page and
up to ten links it names inside the application, each below 500) and `same` (an `http`
probe whose answer has the same status and shape on the running version and the copy).

Every request is a GET from a probe container inside the application's own network
(`Backend.probe_http`), as the adapter's checks are: nothing leaves the seal of a copy,
and the running application is only read. Redirects are not followed: a 3xx is an
answer.

A new version may have moved a service from plain HTTP to HTTPS. A probe follows it there
only when nothing is left to guess (`_https_of`): the old port is gone, the service has
exactly one TCP port, and that port answers with a certificate of the authority the
service itself names. In any other case the probe fails, and a person decides.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import Field, ValidationError

from opstend.core.models import Model
from opstend.i18n import tr
from opstend.workloads import manager
from opstend.workloads.backends import backend_for
from opstend.workloads.catalog import ControlAction
from opstend.workloads.models import Workload
from opstend.workloads.reviews.model import Probe

MOST = 20
LINKS = 10
BODY_CHARS = 200_000
CONNECTION_SECONDS = 60
_HREF = re.compile(r"""<a\s[^>]*?href\s*=\s*["']([^"'#]+)""", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
# An address without a user, a path or anything else a service might put into it.
_BASE = re.compile(r"https://([A-Za-z0-9][A-Za-z0-9.-]*|\[[0-9A-Fa-f:]+\])(:[0-9]{1,5})?")
_PATH = re.compile(r"^/[A-Za-z0-9._~!$&'()*+,;=:@%/?-]*$")


class ProbeSpec(Model):
    kind: Literal["http", "tcp", "command", "page", "same"]
    service: str
    port: int | None = Field(default=None, ge=1, le=65535)
    path: str = "/"
    status: int | None = Field(default=None, ge=100, le=599)
    text: str = Field(default="", max_length=200)

    @property
    def target(self) -> str:
        if self.kind == "command":
            return tr("{step}: {reason}", step=self.service, reason=tr("check command"))
        if self.kind == "tcp":
            return f"{self.service}:{self.port}"
        return f"{self.service}:{self.port}{self.path}"


def _ports(w: Workload) -> set[tuple[str, int]]:
    return {(s.name, p.container) for s in w.services for p in s.ports}


def _commands(w: Workload) -> set[str]:
    return {str(t["service"]) for t in w.tests if t.get("command")}


def validate(raw: list[Any], w: Workload) -> list[ProbeSpec]:
    """The probes that fit their kinds and this application: ports of its own services,
    paths inside it, GET only, a command only as one of its checks. At most `MOST`."""
    out: list[ProbeSpec] = []
    ports, commands = _ports(w), _commands(w)
    for item in raw:
        if not isinstance(item, dict) or item.get("method", "GET").upper() != "GET":
            continue
        if item.get("kind") == "command" and "command" in item:
            continue  # only the adapter's own check command, never one given here
        known = {k: v for k, v in item.items() if k in ProbeSpec.model_fields}
        try:
            spec = ProbeSpec.model_validate(known)
        except ValidationError:
            continue
        if spec.kind == "command":
            if spec.service not in commands:
                continue
        elif (spec.service, spec.port or 0) not in ports:
            continue
        if spec.kind != "command" and (not _PATH.match(spec.path) or spec.path.startswith("//")):
            continue
        out.append(spec)
        if len(out) == MOST:
            break
    return out


def default_probes(w: Workload) -> list[ProbeSpec]:
    """Without a model: the start page of each port an HTTP check names, and each such
    check compared between the running version and the copy."""
    checks = [t for t in w.tests if t.get("port") and t.get("path") not in (None, "tcp")]
    out: list[ProbeSpec] = []
    for service, port in dict.fromkeys((str(t["service"]), int(t["port"])) for t in checks):
        out.append(ProbeSpec(kind="page", service=service, port=port))
    out += [
        ProbeSpec(kind="same", service=str(t["service"]), port=int(t["port"]), path=str(t["path"]))
        for t in checks
    ]
    return out[:MOST]


@dataclass
class ProbeRun:
    spec: ProbeSpec
    ok: bool
    detail: str = ""
    shape: tuple[Any, ...] | None = None


def shape(status: int, body: str) -> tuple[Any, ...]:
    """What `same` compares: the status, and the keys of a JSON object or the title of a
    page."""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        return (status, "json", tuple(sorted(data)))
    if (m := _TITLE.search(body)) is not None:
        return (status, "title", " ".join(m.group(1).split()))
    return (status, "", None)


@dataclass(frozen=True)
class _Place:
    """Where a probe asks: the service's port, how to reach it, and what the report says
    about a move. `ca_pem` is set when the port speaks HTTPS."""

    port: int | None
    base: str
    note: str = ""
    ca_pem: str = ""


async def _get(
    backend: Any, runner: Any, w: Workload, service: str, place: _Place, url: str
) -> tuple[int, str, str]:
    """The status (0 without an answer), the body and what went wrong."""
    if place.ca_pem:
        res = await backend.probe_https(runner, w.network_name, url, service, place.ca_pem)
    else:
        res = await backend.probe_http(runner, w.network_name, url)
    body, _, code = res.stdout.rpartition("\n")
    status = int(code) if code.strip().isdigit() else 0
    return status, body[:BODY_CHARS], res.stderr


def _inside(base: str, href: str) -> str | None:
    url = urljoin(base, href.strip())
    one, two = urlsplit(base), urlsplit(url)
    if (two.scheme, two.netloc) != (one.scheme, one.netloc):
        return None
    return url.split("#", 1)[0]


def _tcp_ports(w: Workload, service: str) -> set[int]:
    return {
        p.container
        for s in w.services
        if s.name == service
        for p in s.ports
        if str(getattr(p, "protocol", "tcp")) == "tcp"
    }


def _port_in(spec: ProbeSpec, w: Workload) -> int | None:
    """The probe's port in `w`. A new version may have moved it: then the one port its
    own HTTP check names for that service, if it has a TCP port there; else the old one
    (and the probe fails, as it should when the port is gone)."""
    if spec.port is None or (spec.service, spec.port) in _ports(w):
        return spec.port
    checked = {
        int(t["port"])
        for t in w.tests
        if str(t.get("service")) == spec.service
        and t.get("port")
        and t.get("path") not in (None, "tcp")
    }
    moved = checked & _tcp_ports(w, spec.service)
    return moved.pop() if len(moved) == 1 else spec.port


async def _authority(
    w: Workload, runner: Any, backend: Any, action: ControlAction, port: int
) -> tuple[str, str] | None:
    """The address and the certificate authority the service names for itself: its action
    `connection`, run beside it in `w`. None when it does not say, or names another port.
    What the command printed is never shown: it may hold secrets."""
    from opstend import vulndata

    found = next(s for s in w.services if s.name == action.service)
    name = f"{w.id}-action-{uuid.uuid4().hex[:8]}"
    try:
        argv = backend.one_off_args(w, found, action.command, name)
        try:
            res = await runner.run(argv, check=False, timeout=CONNECTION_SECONDS)
        finally:
            await backend.discard(runner, [name], force=True)
        if res.code != 0:
            return None
        said = vulndata.checked_connection(vulndata.parse_connection(res.stdout), port)
    except RuntimeError:  # no answer in time, not this runtime, or not these data
        return None
    base = said["url"].rstrip("/")
    return (base, said["ca_pem"]) if _BASE.fullmatch(base) else None


async def _https_of(
    spec: ProbeSpec, w: Workload, runner: Any, backend: Any, action: ControlAction | None
) -> _Place | None:
    """Where the service of a probe answers over HTTPS now that its port is gone, or None
    when that is not certain. A place with a note but without `ca_pem` did not pass."""
    ports = _tcp_ports(w, spec.service)
    if (spec.service, spec.port or 0) in _ports(w) or len(ports) != 1:
        return None
    if action is None or action.service != spec.service:
        return None
    port = ports.pop()
    named = await _authority(w, runner, backend, action, port)
    if named is None:
        error = tr("The service did not give its certificate authority.")
    else:
        place = _Place(
            port,
            named[0],
            tr("Moved from HTTP on port {old} to HTTPS on port {new}.", old=spec.port, new=port),
            named[1],
        )
        try:
            status, _, stderr = await _get(
                backend, runner, w, spec.service, place, f"{place.base}/"
            )
        except RuntimeError:
            status, stderr = 0, ""
        if status:
            return place
        error = next((x for x in stderr.splitlines() if x.startswith("curl:")), "")[:200]
        error = error or tr("The port does not answer.")
    note = tr(
        "Port {old} is gone, and HTTPS on port {new} could not be verified: {error}",
        old=spec.port,
        new=port,
        error=error,
    )
    return _Place(spec.port, f"http://{spec.service}:{spec.port}", note)


async def _place(
    spec: ProbeSpec, w: Workload, runner: Any, backend: Any, action: ControlAction | None
) -> _Place:
    port = _port_in(spec, w)
    if port == spec.port:
        moved = await _https_of(spec, w, runner, backend, action)
        if moved is not None:
            return moved
        return _Place(port, f"http://{spec.service}:{port}")
    note = tr("The port moved from {old} to {new}.", old=spec.port, new=port)
    return _Place(port, f"http://{spec.service}:{port}", note)


async def _one(spec: ProbeSpec, w: Workload, runner: Any, backend: Any, at: _Place) -> ProbeRun:
    if spec.kind == "tcp":
        res = await backend.probe_tcp(runner, w.network_name, spec.service, at.port)
        ok = res.code in (0, 28, 49)
        return ProbeRun(spec, ok, at.note or ("" if ok else tr("The port does not answer.")))
    if spec.kind == "page":
        start = f"{at.base}/"
        status, body, _ = await _get(backend, runner, w, spec.service, at, start)
        bad = [] if 0 < status < 500 else [f"/ ({status or '-'})"]
        seen = {start}
        links = [u for h in _HREF.findall(body) if (u := _inside(start, h)) and u not in seen]
        for url in list(dict.fromkeys(links))[:LINKS]:
            code, _, _ = await _get(backend, runner, w, spec.service, at, url)
            if not 0 < code < 500:
                bad.append(f"{urlsplit(url).path} ({code or '-'})")
        if bad:
            failed = tr("Pages that failed: {pages}", pages=", ".join(bad))
            return ProbeRun(spec, False, _with(failed, at))
        return ProbeRun(spec, True, at.note)
    status, body, _ = await _get(backend, runner, w, spec.service, at, at.base + spec.path)
    ok = 0 < status < 400 if spec.status is None else status == spec.status
    detail = at.note
    if not ok:
        detail = _with(tr("Answered {status}", status=status or "-"), at)
    elif spec.text and spec.text not in body:
        ok, detail = False, _with(tr("The expected text is missing."), at)
    return ProbeRun(spec, ok, detail, shape(status, body))


def _with(problem: str, at: _Place) -> str:
    """A failure, and the move that may explain it."""
    return f"{problem} · {at.note}" if at.note else problem


async def run(
    specs: list[ProbeSpec],
    w: Workload,
    runner: Any,
    *,
    backend: Any = None,
    connection: ControlAction | None = None,
) -> list[ProbeRun]:
    """Run probes against `w` (the copy, or the running application) from inside its
    own network. `connection` is the action of its adapter that names its certificate
    authority: without it no probe follows a service to HTTPS."""
    backend = backend or backend_for(w)
    places: dict[tuple[str, int | None], _Place] = {}
    out: list[ProbeRun] = []
    for spec in specs:
        if spec.kind == "command":
            test = next(
                t for t in w.tests if t.get("command") and str(t["service"]) == spec.service
            )
            ok, said = await manager.command_check(w, runner, test, None)
            out.append(ProbeRun(spec, ok, said))
            continue
        key = (spec.service, spec.port)
        if key not in places:
            places[key] = await _place(spec, w, runner, backend, connection)
        out.append(await _one(spec, w, runner, backend, places[key]))
    return out


def compare(running: list[ProbeRun], copy: list[ProbeRun]) -> list[Probe]:
    """The probes for the report: each on the running version and on the copy. A `same`
    probe passes on the copy only with the running version's shape."""
    before = {id(r.spec): r for r in running}
    by_spec = {r.spec.model_dump_json(): r for r in running}
    out: list[Probe] = []
    for c in copy:
        r = before.get(id(c.spec)) or by_spec.get(c.spec.model_dump_json())
        ok_copy, detail = c.ok, c.detail
        if c.spec.kind == "same" and r is not None and r.ok and ok_copy and r.shape != c.shape:
            ok_copy, detail = False, tr("The answer differs from the running version's.")
        out.append(
            Probe(kind=c.spec.kind, target=c.spec.target, ok_running=r.ok if r else None,
                  ok_copy=ok_copy, detail=detail)
        )  # fmt: skip
    return out
