"""Probes: trying an application the way a person would, within fixed kinds.

`http` (a GET with an expected status and text), `tcp` (a port answers), `command` (the
command of one of the adapter's own checks, never a free one), `page` (the start page and
up to ten links it names inside the application, each below 500) and `same` (an `http`
probe whose answer has the same status and shape on the running version and the copy).

Every request is a GET from a probe container inside the application's own network
(`Backend.probe_http`), as the adapter's checks are: nothing leaves the seal of a copy,
and the running application is only read. Redirects are not followed: a 3xx is an
answer.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

from pydantic import Field, ValidationError

from opstend.core.models import Model
from opstend.i18n import tr
from opstend.workloads import manager
from opstend.workloads.backends import backend_for
from opstend.workloads.models import Workload
from opstend.workloads.reviews.model import Probe

MOST = 20
LINKS = 10
BODY_CHARS = 200_000
_HREF = re.compile(r"""<a\s[^>]*?href\s*=\s*["']([^"'#]+)""", re.I)
_TITLE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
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
            return f"{self.service}: {tr('check command')}"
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


async def _get(backend: Any, runner: Any, w: Workload, url: str) -> tuple[int, str]:
    res = await backend.probe_http(runner, w.network_name, url)
    body, _, code = res.stdout.rpartition("\n")
    return (int(code) if code.strip().isdigit() else 0), body[:BODY_CHARS]


def _inside(base: str, href: str) -> str | None:
    url = urljoin(base, href.strip())
    one, two = urlsplit(base), urlsplit(url)
    if (two.scheme, two.netloc) != (one.scheme, one.netloc):
        return None
    return url.split("#", 1)[0]


def _port_in(spec: ProbeSpec, w: Workload) -> int | None:
    """The probe's port in `w`. A new version may have moved it: then the one port its
    own HTTP check names for that service, if it has a TCP port there; else the old one
    (and the probe fails, as it should when the port is gone)."""
    if spec.port is None or (spec.service, spec.port) in _ports(w):
        return spec.port
    tcp = {
        p.container
        for s in w.services
        if s.name == spec.service
        for p in s.ports
        if str(getattr(p, "protocol", "tcp")) == "tcp"
    }
    checked = {
        int(t["port"])
        for t in w.tests
        if str(t.get("service")) == spec.service
        and t.get("port")
        and t.get("path") not in (None, "tcp")
    }
    moved = checked & tcp
    return moved.pop() if len(moved) == 1 else spec.port


def _moved(spec: ProbeSpec, port: int | None) -> str:
    if port == spec.port:
        return ""
    return tr("The port moved from {old} to {new}.", old=spec.port, new=port)


async def _one(spec: ProbeSpec, w: Workload, runner: Any, backend: Any) -> ProbeRun:
    port = _port_in(spec, w)
    if spec.kind == "tcp":
        res = await backend.probe_tcp(runner, w.network_name, spec.service, port)
        ok = res.code in (0, 28, 49)
        return ProbeRun(spec, ok, "" if ok else tr("The port does not answer."))
    if spec.kind == "command":
        test = next(t for t in w.tests if t.get("command") and str(t["service"]) == spec.service)
        ok, said = await manager.command_check(w, runner, test, None)
        return ProbeRun(spec, ok, said)
    base = f"http://{spec.service}:{port}"
    if spec.kind == "page":
        start = f"{base}/"
        status, body = await _get(backend, runner, w, start)
        bad = [] if 0 < status < 500 else [f"/ ({status or '-'})"]
        seen = {start}
        links = [u for h in _HREF.findall(body) if (u := _inside(start, h)) and u not in seen]
        for url in list(dict.fromkeys(links))[:LINKS]:
            code, _ = await _get(backend, runner, w, url)
            if not 0 < code < 500:
                bad.append(f"{urlsplit(url).path} ({code or '-'})")
        if bad:
            return ProbeRun(spec, False, tr("Pages that failed: {pages}", pages=", ".join(bad)))
        return ProbeRun(spec, True, _moved(spec, port))
    status, body = await _get(backend, runner, w, base + spec.path)
    ok = 0 < status < 400 if spec.status is None else status == spec.status
    detail = _moved(spec, port)
    if not ok:
        detail = tr("Answered {status}", status=status or "-")
    elif spec.text and spec.text not in body:
        ok, detail = False, tr("The expected text is missing.")
    return ProbeRun(spec, ok, detail, shape(status, body))


async def run(
    specs: list[ProbeSpec], w: Workload, runner: Any, *, backend: Any = None
) -> list[ProbeRun]:
    """Run probes against `w` (the copy, or the running application) from inside its
    own network."""
    backend = backend or backend_for(w)
    return [await _one(spec, w, runner, backend) for spec in specs]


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
