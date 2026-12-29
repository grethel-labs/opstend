"""API of the public entry: the slot itself and the publications (see opstend.entry).

Everything that changes what the internet reaches is a job with a preview that a person
approves. An entry is open to everyone, limited to address ranges, or asks people to
sign in first through the identity slot (see opstend.entry.guard). A publication leads to an application, a virtual machine or
container, a host or a private address, over HTTPS or as a forwarded TCP or UDP port.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

from opstend import ai_keys
from opstend.api import settings_index_api
from opstend.core.host_names import name_of, node_names
from opstend.core.jobs import Job, JobError, JobState, Step
from opstend.core.models import Publication, PublicationState
from opstend.entry import caddy, guard, paths, preflight, trust
from opstend.entry import endpoint as endpoint_mod
from opstend.entry import image as own_image
from opstend.entry import service as entry
from opstend.entry.endpoint import GROUP, Endpoint, PathRule, SignIn, path_of
from opstend.i18n import joined, tr
from opstend.refusals import Said
from opstend.workloads import entry_ports, manager
from opstend.workloads.models import Environment, Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.entry")

URL = r"^https://[A-Za-z0-9.\-]+(:\d{1,5})?(/[A-Za-z0-9._~/\-]*)?$"


class Install(BaseModel):
    """Run the public entry on a host."""

    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=200)
    acme_directory: str = Field(default=caddy.LETS_ENCRYPT, pattern=URL, max_length=300)
    acme_email: str = Field(default="", max_length=200, pattern=r"^([^@\s]+@[^@\s]+)?$")
    acme_root: str = Field(default="", max_length=20000)
    public_addresses: list[str] = Field(default_factory=list, max_length=4)
    # An image of your own instead of the one OpsTend provides, named by its digest
    # (registry/name@sha256:…). Empty: OpsTend's default, which it also keeps up to date.
    image: str = Field(default="", max_length=400)


class Image(BaseModel):
    """The image an entry runs from. Empty: the one OpsTend provides."""

    model_config = ConfigDict(extra="forbid")
    image: str = Field(default="", max_length=400)


class External(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


# Ports of administration interfaces: published to everyone without a sign-in in front,
# they need an explicit choice (SSH, remote desktop, VNC, Proxmox, OpsTend, Cockpit).
ADMIN_PORTS = frozenset({22, 3389, 5900, 8006, 8443, 9090})


class SignInChoice(BaseModel):
    """Whether people sign in through the identity slot before the entry lets them
    through, and which groups may pass. Empty `groups`: anyone who can sign in."""

    model_config = ConfigDict(extra="forbid")
    mode: Literal["none", "required"]
    groups: list[str] = Field(default_factory=list, max_length=32)


class PathChoice(BaseModel):
    """What a published name does with a path and everything below it: `blocked`,
    `sign_in` (people sign in first) or `open`."""

    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=2, max_length=200)
    mode: Literal["blocked", "sign_in", "open"] = "blocked"


class PathsChoice(BaseModel):
    """The rules for the paths of a published name, all of them, and which groups may
    pass where a path asks for sign-in (empty: anyone who can sign in). A path the
    application's adapter wants closed and that is not named here is blocked."""

    model_config = ConfigDict(extra="forbid")
    paths: list[PathChoice] = Field(max_length=32)
    path_groups: list[str] = Field(default_factory=list, max_length=32)


def one_authority(pem: str) -> str:
    """The authority a person hands in is one certificate; checked with the request, so
    every caller is told the same."""
    if pem.strip():
        try:
            trust.one_certificate(pem.strip())
        except ValueError:
            raise Said(tr("The authority is one certificate in PEM format.")) from None
    return pem


class NewPublication(BaseModel):
    """Publish one port of an application, a virtual machine or container, a host or a
    private address under a host name: over HTTPS through the entry's reverse proxy, or
    as a TCP or UDP port the entry's host forwards as it is."""

    model_config = ConfigDict(extra="forbid")
    # What it leads to. workload: `workload` and `service`; guest: `guest` (its id, such
    # as pve:<cluster>:<vmid>); host: `host` (its id); address: a private IPv4 `address`
    # that node `via` reaches (empty: the VPN hub).
    kind: Literal["workload", "guest", "host", "address"] = "workload"
    workload: str | None = Field(default=None, max_length=100)
    service: str | None = Field(default=None, max_length=60)
    guest: str | None = Field(default=None, max_length=200)
    host: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=15)
    via: str | None = Field(default=None, max_length=100)
    port: int = Field(ge=1, le=65535)  # the port at the target
    hostname: str = Field(min_length=1, max_length=253)
    # http: HTTPS with a certificate through the entry. tcp/udp: `public_port` of the
    # entry's host is forwarded to the target as it is (no certificate, no sign-in).
    protocol: Literal["http", "tcp", "udp"] = "http"
    public_port: int | None = Field(default=None, ge=1, le=65535)
    # http: the target itself answers over HTTPS.
    upstream_https: bool = False
    # http with `upstream_https`: whether the target's certificate is checked. verify: it is
    # read now and shown in the preview with its fingerprint, against `upstream_authority`
    # (the certificate of the authority that issues it, PEM) where one is given.
    upstream_check: Literal["verify", "none"] = "verify"
    upstream_authority: str = Field(default="", max_length=trust.MAX_PEM)

    @field_validator("upstream_authority")
    @classmethod
    def _upstream_authority(cls, value: str, info: ValidationInfo) -> str:
        # Only where it is used: a target that is not checked has no authority to read.
        if info.data.get("upstream_https") and info.data.get("upstream_check") == "verify":
            return one_authority(value)
        return value

    # Address ranges that may open it (such as the VPN and the local network). Empty:
    # anyone.
    access: list[str] = Field(default_factory=list, max_length=32)
    # tcp/udp without `access`: the person chose to open the port to everyone.
    open_to_everyone: bool = False
    # An administration port (SSH, Proxmox, ...) open to everyone without a sign-in: the
    # person chose it knowingly.
    admin_port_ok: bool = False
    # acme: from the entry's certificate authority. internal: from Caddy's own
    # authority, for names that are not public.
    certificate: Literal["acme", "internal"] = "acme"
    max_upload_mb: int = Field(default=1024, ge=1, le=102400)
    # Sign-in in front of a web publication. Unset: required for a name open to everyone
    # when a sign-in service runs (and the name does not lead to it), else none.
    sign_in: SignInChoice | None = None
    # Paths this name blocks or opens only after sign-in (http only), and the groups for
    # the latter. A path the application's adapter wants closed (an administration page)
    # is blocked unless it is named here.
    paths: list[PathChoice] = Field(default_factory=list, max_length=32)
    path_groups: list[str] = Field(default_factory=list, max_length=32)


class AccessChoice(BaseModel):
    """Who may open a publication: address ranges, or nobody limited (empty)."""

    model_config = ConfigDict(extra="forbid")
    access: list[str] = Field(default_factory=list, max_length=32)
    # As when publishing: a TCP or UDP port opened to everyone, an administration port
    # opened to everyone without a sign-in in front, chosen knowingly.
    open_to_everyone: bool = False
    admin_port_ok: bool = False


class TargetCheck(BaseModel):
    """How the certificate of a target that speaks HTTPS is checked (see
    `NewPublication`)."""

    model_config = ConfigDict(extra="forbid")
    check: Literal["verify", "none"] = "verify"
    authority: str = Field(default="", max_length=trust.MAX_PEM)

    @field_validator("authority")
    @classmethod
    def _authority(cls, value: str, info: ValidationInfo) -> str:
        return one_authority(value) if info.data.get("check") == "verify" else value


class ProtectedApplication(BaseModel):
    """An HTTPS publication of one application port for named sign-in groups."""

    model_config = ConfigDict(extra="forbid")
    workload: str = Field(min_length=1, max_length=100)
    service: str = Field(min_length=1, max_length=60)
    port: int = Field(ge=1, le=65535)
    hostname: str = Field(min_length=1, max_length=253)
    groups: list[str] = Field(min_length=1, max_length=32)
    access: list[str] = Field(default_factory=list, max_length=32)
    certificate: Literal["acme", "internal"] = "acme"
    upstream_https: bool = False
    upstream_check: Literal["verify", "none"] = "verify"  # as in `NewPublication`
    upstream_authority: str = Field(default="", max_length=trust.MAX_PEM)

    @field_validator("upstream_authority")
    @classmethod
    def _upstream_authority(cls, value: str, info: ValidationInfo) -> str:
        # Here too: the handler builds a `NewPublication` from this, past the request's check.
        if info.data.get("upstream_https") and info.data.get("upstream_check") == "verify":
            return one_authority(value)
        return value

    max_upload_mb: int = Field(default=1024, ge=1, le=102400)
    # As in `NewPublication`; the name asks for sign-in as a whole, so a path is blocked
    # or open to those who signed in.
    paths: list[PathChoice] = Field(default_factory=list, max_length=32)


class Preflight(BaseModel):
    """A host name to check, and optionally what it would lead to (the fields of
    `NewPublication`): then whether the entries can reach that target is checked too."""

    model_config = ConfigDict(extra="forbid")
    hostname: str = Field(min_length=1, max_length=253)
    certificate: Literal["acme", "internal"] = "acme"
    protocol: Literal["http", "tcp", "udp"] = "http"
    kind: Literal["workload", "guest", "host", "address"] = "workload"
    workload: str | None = Field(default=None, max_length=100)
    service: str | None = Field(default=None, max_length=60)
    guest: str | None = Field(default=None, max_length=200)
    host: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=15)
    via: str | None = Field(default=None, max_length=100)
    port: int | None = Field(default=None, ge=1, le=65535)
    public_port: int | None = Field(default=None, ge=1, le=65535)
    upstream_https: bool = False
    access: list[str] = Field(default_factory=list, max_length=32)


_KIND_FIELDS = {
    "workload": ("workload", "service"),
    "guest": ("guest",),
    "host": ("host",),
    "address": ("address", "via"),
}


def _endpoint(body: NewPublication | Preflight, port: int) -> Endpoint:
    """What a request leads to; ValueError when the fields of its kind are missing."""
    return Endpoint(
        kind=body.kind, port=port, **{k: getattr(body, k) for k in _KIND_FIELDS[body.kind]}
    )


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
) -> None:
    def adapters() -> dict[str, Any]:
        return dict(rt.adapters())

    async def job(title: Any, target: str, steps: list[Step], user: str, reason: str = "") -> Any:
        from opstend.api.app import dump

        created = await rt.engine.preview(
            Job(title=title, category="network", target=target, steps=steps,
                requested_by=user, reason=reason)
        )  # fmt: skip
        if not created.title:
            created.title = created.steps[0].effect
            await rt.engine._save(created)
        return dump(created)

    def names() -> dict[str, str]:
        return {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}

    def listed() -> list[dict[str, Any]]:
        from opstend.api.app import dump

        known = names()
        found = adapters()
        return [dump(entry.shown(rt.store, p, known, found)) for p in entry.publications(rt.store)]

    def rules(body: NewPublication | PathsChoice, closed: list[Any]) -> list[PathRule]:
        """The rules as they are stored, or 422/409 with what is wrong."""
        out = []
        for choice in body.paths:
            try:
                out.append(PathRule(path=path_of(choice.path), mode=choice.mode))
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if problem := paths.twice(out):
            raise HTTPException(422, problem)
        done = paths.completed(out, closed)
        if done and not rt.demo and (old := paths.old_nodes(rt.store)):
            raise HTTPException(409, paths.wait_text(old))
        return done

    async def target_check(pub: Publication, check: str, authority: str) -> trust.TargetTrust:
        """How the target is checked, from what it shows now, or 422/409 with why not."""
        if check == "none":
            return trust.TargetTrust(check="none")
        if not rt.demo and (old := trust.old_nodes(rt.store)):
            raise HTTPException(409, trust.wait_text(old))
        authority = authority.strip()
        seen = await entry.read_target(rt.entry_ctx(), pub, authority=authority)
        if seen.found is None:
            raise HTTPException(
                422,
                tr(
                    "{reason} Correct that, or choose explicitly not to check the certificate.",
                    reason=trust.reason(seen.why, seen.detail),
                ),
            )
        return seen.found

    def closed_there(w: Workload, service: str, port: int) -> dict[str, Any]:
        """`closed_paths` of a port, where its adapter names any."""
        found = paths.closed_by_adapter(adapters(), w.adapter, service, port)
        return {"closed_paths": paths.told(found)} if found else {}

    def get(pub_id: str) -> Publication:
        doc = rt.store.get("publication", pub_id)
        if doc is None:
            raise HTTPException(404, tr("This public entry no longer exists."))
        return Publication.model_validate(doc)

    @app.get("/api/public-entry")
    async def state(_: Any = Depends(viewer)) -> dict[str, Any]:
        """What fills the slot "public access": nothing, Caddy run by OpsTend (on which
        hosts, with which certificate authority), or a reverse proxy of your own; and the
        hosts an entry can run on.
        """
        out = entry.overview(rt.store, adapters())
        taken = {e["host"] for e in out["entries"]}
        managed = {n.host_id for n in rt.fleet().nodes() if n.host_id}
        out["hosts"] = [
            {"id": h.id, "name": h.name, "address": h.address}
            for h in rt.fleet().hosts()
            if h.platform == "linux" and h.id in managed and h.id not in taken
        ]
        out["default_directory"] = caddy.LETS_ENCRYPT
        return out

    @app.get("/api/public-entry/routes")
    async def routes_for_a_proxy(_: Any = Depends(viewer)) -> dict[str, Any]:
        """For a reverse proxy of your own: every host name to serve and the address
        and port to send its requests to (`scheme`: plain HTTP, or HTTPS where the target
        answers so with a certificate of its own), who may open it (`access`: address
        ranges; empty means anyone), the paths the proxy must refuse with everything below
        them (`blocked_paths`) and the largest upload. The list is complete: a name
        that is not in it must not be served. Read it with an API token; `format` only
        changes when a field changes its meaning.
        """
        return {
            "format": 1,
            "provider": entry.provider(rt.store, adapters()),
            "routes": entry.external_routes(rt.store, adapters()),
        }

    @app.post("/api/public-entry")
    async def install(body: Install, request: Request, s: Any = Depends(admin)) -> Any:
        """Run the public entry (Caddy) on a host: one job with a preview. Ports 80 and
        443 of that host then answer for the names you publish. A second entry on another
        host serves the same names. The certificate authority is Let's Encrypt unless
        another ACME directory (RFC 8555) is given, with its root certificate if public
        lists do not know it.
        """
        found = entry.entries(rt.store, adapters())
        if len(found) >= entry.MAX_ENTRIES:
            raise HTTPException(409, tr("Two entries run already."))
        if any(e.host_id == body.host for e in found):
            raise HTTPException(409, tr("An entry runs on this host already."))
        host = rt.store.get("host", body.host)
        if host is None or not host.get("address"):
            raise HTTPException(404, tr("Host not found"))
        addresses = []
        for value in body.public_addresses:
            if problem := _address_problem(value):
                raise HTTPException(422, problem)
            addresses.append(value.strip())
        root = body.acme_root.strip()
        if root and "-----BEGIN CERTIFICATE-----" not in root:
            raise HTTPException(
                422, tr("The root certificate must be in PEM form (-----BEGIN CERTIFICATE-----).")
            )
        ctx = rt.entry_ctx()
        chosen = body.image.strip()
        if found and not chosen and own_image.own(found[0], adapters()[entry.ADAPTER]):
            # Both entries run the same Caddy, unless another image is named.
            chosen = found[0].services[0].image or ""
        if chosen and (wrong := own_image.problem(chosen)):
            raise HTTPException(422, wrong)
        if ctx.live:
            # Something else on that host answering on 80 or 443 would keep Caddy out.
            try:
                seen = await ctx.runner(body.host).run(["ss", "-Htln"], check=False, timeout=30)
                busy = sorted(preflight.listeners(seen.stdout) & set(preflight.PORTS))
            except Exception:
                busy = []
            if busy:
                raise HTTPException(
                    409,
                    tr(
                        "Port {ports} on {host} is in use by another program. Stop that "
                        "program, or choose another host.",
                        ports=" / ".join(str(p) for p in busy),
                        host=name_of(rt.store, body.host),
                    ),
                )
        taken = {d["id"] for d in rt.store.list("workload") if d.get("state") != "removed"}
        wid = next(
            c for n in range(1, 100) if (c := "entry" if n == 1 else f"entry-{n}") not in taken
        )
        settings: dict[str, Any] = {
            "acme_directory": body.acme_directory,
            "acme_email": body.acme_email,
            "acme_root": root,
            "public_addresses": ", ".join(addresses),
        }
        if found:
            # Both entries serve the same names with certificates of the same authority.
            first = found[0].settings
            for key in ("acme_directory", "acme_email", "acme_root"):
                settings[key] = first.get(key, settings[key])
        request_ = manager.InstallRequest(
            adapter=entry.ADAPTER,
            id=wid,
            name=tr("Public entry") if wid == "entry" else tr("{name} 2", name=tr("Public entry")),
            host=body.host,
            environment=Environment.PRODUCTION,
            settings=settings,
        )
        images = None
        if chosen:
            # An image of your own is checked on that host before anything is stored:
            # it is fetched, asked for its Caddy version and given the configuration
            # this entry would get, sealed in like the entry itself.
            would_be = entry.candidate(adapters(), wid, body.host, settings, chosen)
            try:
                await entry.check_image(ctx, would_be, chosen)
            except own_image.Refused as exc:
                raise HTTPException(422, str(exc)) from exc
            images = {entry.SERVICE: chosen}
        return await request.app.state.install_with(
            request_, s, [Step(action="entry.apply", params={})], images=images
        )

    @app.put("/api/public-entry/{workload_id}/image")
    async def use_image(workload_id: str, body: Image, s: Any = Depends(admin)) -> Any:
        """Run an entry from an image of your own, another one, or (empty) the one
        OpsTend provides again: one job with a preview. An image of your own is named
        by its digest and checked first on the entry's host - its Caddy version, and
        whether Caddy in it accepts the configuration OpsTend writes -; a refusal says
        what is wrong, and nothing changes. The switch is tried on a copy of the
        entry's data, and the previous image runs again if the new one fails. OpsTend
        offers no updates for an image of your own.
        """
        found = {e.id: e for e in entry.entries(rt.store, adapters())}
        if workload_id not in found:
            raise HTTPException(404, tr("This is not a public entry."))
        w = found[workload_id]
        chosen = body.image.strip()
        wanted = chosen or own_image.default(adapters()[entry.ADAPTER])
        if w.services[0].image == wanted:
            raise HTTPException(409, tr("The entry runs this image already."))
        version = ""
        if chosen:
            try:
                version = await entry.check_image(rt.entry_ctx(), w, chosen)
            except own_image.Refused as exc:
                raise HTTPException(422, str(exc)) from exc
        return await job(
            "",
            f"workload/{w.id}",
            [
                Step(
                    action="entry.image",
                    params={"workload": w.id, "image": chosen, "version": version},
                ),
                Step(action="entry.apply", params={}),
            ],
            s.user,
            reason=tr(
                "OpsTend offers no updates for an image of your own: a newer one is your choice."
            )
            if chosen
            else tr("OpsTend keeps the image it provides up to date."),
        )

    @app.delete("/api/public-entry/{workload_id}")
    async def remove(workload_id: str, s: Any = Depends(admin)) -> Any:
        """Remove an entry OpsTend runs: one job. Its certificates go with it. If it was
        the last one, the names it served no longer answer; the public entries stay
        listed and work again when an entry is set up.
        """
        found = {e.id: e for e in entry.entries(rt.store, adapters())}
        if workload_id not in found:
            raise HTTPException(404, tr("This is not a public entry."))
        w = found[workload_id]
        return await job(
            tr("Remove {name}", name=w.name),
            f"workload/{w.id}",
            [
                Step(action="entry.release", params={"workload": w.id}),
                Step(action="workload.remove", params={"workload": w.id, "purge": True}),
            ],
            s.user,
            reason=tr("The names it serves stop answering unless another entry serves them too."),
        )

    @app.put("/api/public-entry/external")
    async def use_external(body: External, request: Request, s: Any = Depends(admin)) -> Any:
        """Say that a reverse proxy of your own is the public entry (or no longer): prepares a
        job (`202`). OpsTend then only lists, for each public entry, the host name and where to
        send its requests, and counts those applications as reached from the internet.
        """
        return await settings_index_api.replace(
            rt, request, s, "entry", {"enabled": body.enabled},
            lambda: entry.overview(rt.store, adapters()),
        )  # fmt: skip

    @app.post("/api/public-entry/apply")
    async def apply(s: Any = Depends(operator)) -> Any:
        """Check and load the entry's configuration again, and set the firewall rules
        that belong to it: a job. Nothing changes if everything is up to date.
        """
        if not entry.entries(rt.store, adapters()):
            raise HTTPException(409, tr("OpsTend runs no public entry."))
        return await job("", "entry/public", [Step(action="entry.apply", params={})], s.user)

    @app.get("/api/publications")
    async def publications(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Every public entry: host name, application, who may open it, where its
        certificate comes from, and what OpsTend last saw (DNS, certificate, requests).
        """
        return listed()

    @app.get("/api/workloads/{workload_id}/publications")
    async def of_application(workload_id: str, _: Any = Depends(viewer)) -> dict[str, Any]:
        """The public entries of one application, the ports that can get one, and
        whether there is an entry at all.
        """
        doc = rt.store.get("workload", workload_id)
        if doc is None:
            raise HTTPException(404, tr("Application not found"))
        w = Workload.model_validate(doc)
        return {
            "provider": entry.provider(rt.store, adapters()),
            "is_entry": w.listen_all,
            "ports": []
            if w.listen_all
            else [{**o, **closed_there(w, o["service"], o["port"])} for o in entry.offered(w)],
            "publications": [p for p in listed() if p["workload_id"] == workload_id],
        }

    def reach_check(body: Preflight, name: str) -> preflight.Check:
        """Whether the entries can reach what the publication would lead to."""
        try:
            document = entry.document(
                rt.store,
                _endpoint(body, int(body.port or 0)),
                hostname=name,
                access=body.access,
                certificate=body.certificate,
                max_upload_mb=1024,
                user="",
                upstream_https=body.upstream_https,
                protocol=body.protocol,
                public_port=body.public_port,
            )
            why = entry.plan_problem(rt.store, adapters(), Publication.model_validate(document))
        except ValueError as exc:
            why = str(exc)
        return preflight.Check(
            "target",
            why is None,
            why or tr("The entry reaches the target."),
        )

    @app.post("/api/publications/preflight")
    async def check(body: Preflight, _: Any = Depends(operator)) -> dict[str, Any]:
        """Check a host name before publishing: is it valid and free, does it point to
        the entry, do ports 80 and 443 answer. Each failed check says what to do. Nothing
        changes.
        """
        from opstend.api.app import dump

        name = body.hostname.strip().lower()
        found = await entry.checks(rt.entry_ctx(), name, body.certificate, protocol=body.protocol)
        if body.port is not None:
            found.append(reach_check(body, name))
        return {
            "hostname": name,
            "ok": not preflight.blocking(found),
            "checks": dump([c.dump() for c in found]),
        }

    @app.get("/api/publications/targets")
    async def targets(_: Any = Depends(viewer)) -> dict[str, Any]:
        """What can be published: applications with the ports they offer outside,
        virtual machines and containers of the hypervisors with the address OpsTend
        knows (empty: none known, such a guest cannot be published now), and hosts with
        their address. A private address that a node reaches can be published as well
        (kind `address`); `nodes` are the nodes that can reach one.
        """
        names = node_names(rt.store.list("node"))
        hosts = {
            d["id"]: {**d, "name": names.get(d["id"]) or d.get("name", d["id"])}
            for d in rt.store.list("host")
        }
        vpn = rt.store.get("vpn", "site") or {}
        workloads = []
        for d in rt.store.list("workload"):
            if d.get("state") in entry.GONE or d.get("environment") == "sandbox":
                continue
            w = Workload.model_validate(d)
            if w.listen_all:
                continue
            workloads.append(
                {
                    "id": w.id,
                    "name": w.name,
                    "state": w.state,
                    "ports": [
                        {
                            "service": s.name,
                            "port": p.container,
                            "protocol": p.protocol,
                            **(closed_there(w, s.name, p.container) if p.protocol == "tcp" else {}),
                        }
                        for s in w.services
                        for p in s.ports
                        if p.exposure in ("lan", "public")
                    ],
                }
            )
        guests = []
        for g in rt.store.list("guest"):
            if g.get("template") or str(g.get("id", "")).startswith("linux:"):
                continue  # containers OpsTend runs are applications
            guests.append(
                {
                    "id": g["id"],
                    "name": g.get("name", g["id"]),
                    "kind": g.get("kind"),
                    "native_id": g.get("native_id"),
                    "host": g.get("host_id"),
                    "host_name": hosts.get(g.get("host_id") or "", {}).get(
                        "name", g.get("host_id")
                    ),
                    "state": g.get("state"),
                    "address": endpoint_mod.guest_address(
                        g.get("nics") or [], vpn.get("networks") or []
                    )
                    if g.get("state") not in ("stopped", "paused")
                    else None,
                }
            )
        return {
            "workloads": sorted(workloads, key=lambda x: str(x["name"]).lower()),
            "guests": sorted(guests, key=lambda x: str(x["name"]).lower()),
            "hosts": sorted(
                (
                    {"id": h["id"], "name": h.get("name", h["id"]), "address": h.get("address", "")}
                    for h in hosts.values()
                ),
                key=lambda x: str(x["name"]).lower(),
            ),
            "nodes": [
                {"id": n["id"], "name": n.get("name", n["id"])}
                for n in rt.store.list("node")
                if n.get("state") != "left"
            ],
        }

    @app.post("/api/publications")
    async def publish(body: NewPublication, s: Any = Depends(operator)) -> Any:
        """Publish a port of an application, a virtual machine or container, a host or a
        private address under a host name: the previewed job, which a person approves.
        Checks that block (see `/api/publications/preflight`) refuse it with what to do;
        warnings are part of the job's reason. A TCP or UDP port needs address ranges or
        `open_to_everyone`; an administration port (SSH, Proxmox, ...) open to everyone
        without sign-in needs `admin_port_ok`. Only the fields of `kind` count.
        """
        provider = entry.provider(rt.store, adapters())
        if provider == "none":
            raise HTTPException(
                409, tr("There is no public entry. Set one up under Settings, Public access.")
            )
        layer4 = body.protocol != "http"
        if layer4 and provider != "managed":
            raise HTTPException(
                409,
                tr(
                    "Only the entry OpsTend runs forwards TCP and UDP; a reverse proxy of your own does not."
                ),
            )
        if body.kind == "workload":
            doc = rt.store.get("workload", body.workload or "")
            if doc is None or doc.get("state") in entry.GONE:
                raise HTTPException(404, tr("Application not found"))
        try:
            endpoint = _endpoint(body, body.port)
        except ValueError as exc:
            raise HTTPException(
                422, tr("Say what to publish: the fields of its kind are missing or wrong.")
            ) from exc
        if layer4 and not body.access and not body.open_to_everyone:
            raise HTTPException(
                422,
                tr(
                    "A TCP or UDP port has no sign-in and no certificate: limit it to address "
                    "ranges, or choose explicitly to open it to everyone."
                ),
            )
        asked = chosen(body.sign_in) if body.sign_in is not None else None
        wanted_groups = checked_groups(body.path_groups)
        if layer4:
            closed = []
        else:
            app_ = rt.store.get("workload", body.workload or "") if body.kind == "workload" else {}
            closed = paths.closed_by_adapter(
                adapters(), (app_ or {}).get("adapter"), body.service, body.port
            )
        path_rules = rules(body, closed)
        name = body.hostname.strip().lower()
        found = await entry.checks(rt.entry_ctx(), name, body.certificate, protocol=body.protocol)
        failed = preflight.blocking(found)
        if failed:
            raise HTTPException(422, " ".join(f"{c.text} {c.todo}".strip() for c in failed))
        try:
            document = entry.document(
                rt.store,
                endpoint,
                hostname=name,
                access=body.access,
                certificate=body.certificate,
                max_upload_mb=body.max_upload_mb,
                user=s.user,
                upstream_https=body.upstream_https,
                protocol=body.protocol,
                public_port=body.public_port,
                sign_in=asked,
                path_rules=path_rules,
                path_groups=wanted_groups if paths.after_sign_in(path_rules) else [],
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        pub = Publication.model_validate(document)
        keys_port = ai_keys.public_port(rt, body.workload) if body.kind == "workload" else None
        if keys_port is not None and not layer4:
            if (body.service, body.port) == keys_port[1:]:
                if asked is not None and asked.mode != "none":
                    raise HTTPException(
                        422,
                        tr(
                            "The port for API keys is used by programs, which cannot sign in "
                            "on a web page; the gateway checks each key itself. Publish it "
                            "without sign-in."
                        ),
                    )
                # The gateway checks every key itself; a sign-in page would stop clients.
                pub, document["sign_in"] = (
                    pub.model_copy(update={"sign_in": SignIn(mode="none")}),
                    {"mode": "none", "groups": []},
                )
                asked = pub.sign_in
            elif (asked is not None and asked.mode == "none") and not body.access:
                raise HTTPException(
                    422,
                    tr(
                        "Of the AI gateway only the port for API keys may be open to everyone "
                        "without sign-in; its other ports lead to its management."
                    ),
                )
        if (
            asked is None
            and not layer4
            and not body.access
            and not paths.after_sign_in(path_rules)  # those ask for it where it is wanted
        ):
            # Open to everyone: people sign in first wherever a sign-in service can ask.
            required = pub.model_copy(update={"sign_in": SignIn(mode="required")})
            if entry.sign_in_problem(rt.store, adapters(), required) is None:
                pub, document["sign_in"] = required, {"mode": "required", "groups": []}
        if problem := entry.sign_in_problem(rt.store, adapters(), pub):
            raise HTTPException(422, problem)
        if body.kind == "workload" and (
            cannot := entry_ports.refusal(
                rt.store,
                adapters(),
                str(body.workload),
                str(body.service),
                int(body.port or 0),
                body.protocol,
            )
        ):
            raise HTTPException(409, cannot)
        if why := entry.plan_problem(rt.store, adapters(), pub):
            # Refused now, with the reason planning knows, before a job exists.
            raise HTTPException(422, why)
        refuse_stopped(pub)
        if body.upstream_https and not layer4 and provider == "managed":
            known = await target_check(pub, body.upstream_check, body.upstream_authority)
            document["upstream_trust"] = known.model_dump(mode="json")
        guarded = guard.guarded(pub)
        if body.port in ADMIN_PORTS and not body.access and not guarded and not body.admin_port_ok:
            raise HTTPException(
                422,
                tr(
                    "Port {port} is the way to administer a machine. Open to everyone and "
                    "without a sign-in in front, anyone may try to log in. Limit it to "
                    "address ranges, or choose explicitly to publish it like this.",
                    port=body.port,
                ),
            )
        warnings = [
            joined([c.text, c.todo] if c.todo else [c.text], " ") for c in found if not c.ok
        ]
        if layer4:
            title = tr(
                "Forward {protocol} port {port} under {hostname} to {target}",
                protocol=body.protocol.upper(),
                port=body.public_port,
                hostname=name,
                target=entry.target_name(rt.store, pub),
            )
            reason = joined(warnings, " ") or tr(
                "No certificate and no sign-in: only who may open it limits it."
            )
        else:
            title = tr(
                "Publish {app} under {hostname}",
                app=(rt.store.get("workload", body.workload or "") or {}).get("name")
                if body.kind == "workload"
                else entry.target_name(rt.store, pub),
                hostname=name,
            )
            reason = joined(warnings, " ")
            if provider == "external" and (shut := paths.blocked(path_rules)):
                refuse = tr(
                    "Your own reverse proxy must refuse these paths itself: {paths}.",
                    paths=", ".join(shut),
                )
                reason = joined([reason, refuse], " ")
            if guard.needs_guard(pub):
                check_first = tr(
                    "Before the name opens, {provider} is asked to check sign-in for it.",
                    provider=_provider_name(rt),
                )
                reason = joined([reason, check_first], " ")
        params = {"publication": document["id"], "document": document}
        dns = None
        if (names := rt.entry_ctx().names) and (dns := await names.planned(name)):
            params["dns"] = dns
        if not layer4 and not warnings:
            said = tr("The name points to the entry, and its ports answer.")
            if dns and not dns["points"]:
                said = (
                    tr(
                        "The name has no record yet; OpsTend enters it in the Directory. "
                        "The entry's ports answer."
                    )
                    if dns["new"]
                    else tr("OpsTend enters the name in the Directory. The entry's ports answer.")
                )
            reason = joined([said, reason], " ") if reason else said
        return await job(
            title,
            entry.job_target(pub),
            [Step(action="publication.publish", params=params)],
            s.user,
            reason=reason,
        )

    @app.post("/api/publications/protected-application")
    async def publish_protected_application(
        body: ProtectedApplication, s: Any = Depends(operator)
    ) -> Any:
        """Preview an HTTPS publication restricted to the given groups at the sign-in
        service. Uses the normal publication checks and approval. The workload must
        offer the requested port and cannot be the sign-in provider itself.
        """
        choice = SignInChoice(mode="required", groups=body.groups)
        wanted = chosen(choice)
        available = await sign_in_groups()
        missing = sorted(set(wanted.groups) - set(available["groups"]))
        if available["listed"] and missing:
            raise HTTPException(
                409,
                tr("The sign-in service does not see these groups yet: {groups}.",
                   groups=", ".join(missing)),
            )  # fmt: skip
        data = body.model_dump(exclude={"groups"})
        return await publish(NewPublication(**data, sign_in=choice), s)

    @app.post("/api/publications/jobs/{job_id}/retry")
    async def retry_protected_application(job_id: str, s: Any = Depends(operator)) -> Any:
        """Preview a fresh protected application publication after a failed job.
        Copies its published address, port, groups and address restrictions from the
        job and checks them again. A new approval is required.
        """
        try:
            previous = rt.engine.get(job_id)
        except JobError as exc:
            raise HTTPException(404, tr("This job does not exist.")) from exc
        steps = previous.steps
        if (
            previous.state not in (JobState.FAILED, JobState.ROLLED_BACK)
            or len(steps) != 1
            or steps[0].action != "publication.publish"
            or not steps[0].params.get("document")
        ):
            raise HTTPException(409, tr("This job cannot be retried as a protected publication."))
        original = Publication.model_validate(steps[0].params["document"])
        if (
            original.endpoint.kind != "workload"
            or original.protocol != "http"
            or original.sign_in.mode != "required"
            or not original.sign_in.groups
            or original.workload_id is None
            or original.service is None
            or original.port is None
            or original.certificate not in ("acme", "internal")
        ):
            raise HTTPException(409, tr("This job cannot be retried as a protected publication."))
        existing = rt.store.get("publication", original.id)
        if existing and existing.get("state") == PublicationState.LIVE:
            raise HTTPException(409, tr("This entry is live already."))
        known = original.upstream_trust
        body = ProtectedApplication(
            workload=original.workload_id, service=original.service, port=original.port,
            hostname=original.hostname, groups=original.sign_in.groups, access=original.access,
            certificate="internal" if original.certificate == "internal" else "acme",
            upstream_https=original.upstream_https,
            upstream_check="none" if known is not None and not known.checked else "verify",
            upstream_authority=known.pem if known and known.check == "authority" else "",
            max_upload_mb=original.max_upload_mb,
            paths=[PathChoice(path=r.path, mode=r.mode) for r in original.paths],
        )  # fmt: skip
        return await publish_protected_application(body, s)

    async def leaving(pub: Any) -> dict[str, Any]:
        """Parameters of a job that stops serving a name, with what becomes of its record."""
        params: dict[str, Any] = {"publication": pub.id}
        if pub.state == PublicationState.LIVE and (names := rt.entry_ctx().names):
            if dns := await names.leaving(pub.hostname, pub.id):
                params["dns"] = dns
        return params

    @app.post("/api/publications/{pub_id}/withdraw")
    async def withdraw(pub_id: str, s: Any = Depends(operator)) -> Any:
        """Stop serving a name without forgetting it: a job. The entry is checked
        afterwards from its own node; the job can be rolled back.
        """
        pub = get(pub_id)
        if pub.state != PublicationState.LIVE:
            raise HTTPException(409, tr("This entry is withdrawn already."))
        return await job(
            "",
            entry.job_target(pub),
            [Step(action="publication.withdraw", params=await leaving(pub))],
            s.user,
        )

    def refuse_stopped(pub: Publication) -> None:
        """A web name is probed after publishing, and taken back where nothing answers:
        for a stopped application that is known before the job."""
        if pub.protocol != "http" or not pub.workload_id:
            return
        doc = rt.store.get("workload", pub.workload_id) or {}
        stopped = doc.get("state") == WorkloadState.STOPPED
        if stopped and entry.provider(rt.store, adapters()) == "managed":
            raise HTTPException(
                409,
                tr(
                    "{name} is stopped, so nothing would answer at the address. Start it "
                    "first, then publish it.",
                    name=doc.get("name") or pub.workload_id,
                ),
            )

    @app.post("/api/publications/{pub_id}/restore")
    async def restore(pub_id: str, s: Any = Depends(operator)) -> Any:
        """Serve a withdrawn name again: the previewed job, which a person approves."""
        pub = get(pub_id)
        if pub.state == PublicationState.LIVE:
            raise HTTPException(409, tr("This entry is live already."))
        found = await entry.checks(
            rt.entry_ctx(), pub.hostname, pub.certificate, exclude=pub.id, protocol=pub.protocol
        )
        failed = preflight.blocking(found)
        if failed:
            raise HTTPException(422, " ".join(f"{c.text} {c.todo}".strip() for c in failed))
        if problem := entry.taken_problem(rt.store, pub):
            raise HTTPException(409, problem)
        if pub.workload_id and (
            cannot := entry_ports.refusal(
                rt.store,
                adapters(),
                pub.workload_id,
                str(pub.service),
                int(pub.port or 0),
                pub.protocol,
            )
        ):
            raise HTTPException(409, cannot)
        refuse_stopped(pub)
        params: dict[str, Any] = {"publication": pub.id}
        if (names := rt.entry_ctx().names) and (dns := await names.planned(pub.hostname)):
            params["dns"] = dns
        return await job(
            "",
            entry.job_target(pub),
            [Step(action="publication.publish", params=params)],
            s.user,
        )

    @app.delete("/api/publications/{pub_id}")
    async def delete(pub_id: str, s: Any = Depends(operator)) -> Any:
        """Remove a public entry for good: a job. The name no longer leads to the
        application; its certificate stays with the entry until it runs out.
        """
        pub = get(pub_id)
        return await job(
            "",
            entry.job_target(pub),
            [Step(action="publication.remove", params=await leaving(pub))],
            s.user,
        )

    @app.put("/api/publications/{pub_id}/sign-in")
    async def change_sign_in(pub_id: str, body: SignInChoice, s: Any = Depends(operator)) -> Any:
        """Ask people to sign in before a web publication, or no longer: a job. With
        `groups`, only their members pass. The identity slot's service is asked first;
        without one, it is refused with what to install."""
        pub = get(pub_id)
        wanted = chosen(body)
        if pub.sign_in == wanted:
            raise HTTPException(409, tr("This entry asks for sign-in like this already."))
        changed = pub.model_copy(update={"sign_in": wanted})
        if problem := entry.sign_in_problem(rt.store, adapters(), changed):
            raise HTTPException(422, problem)
        return await job(
            "",
            entry.job_target(pub),
            [
                Step(
                    action="publication.sign_in",
                    params={"publication": pub.id, "sign_in": wanted.model_dump(mode="json")},
                )
            ],
            s.user,
        )

    @app.put("/api/publications/{pub_id}/paths")
    async def change_paths(pub_id: str, body: PathsChoice, s: Any = Depends(operator)) -> Any:
        """Block paths of a published web name, open them only after sign-in, or open them
        again: a job whose preview shows the rules before and after. `paths` is the
        complete new list; a path the application's adapter wants closed (an
        administration page) is blocked unless it is named with another `mode`. A name
        that asks for sign-in as a whole takes `blocked` and `open` only. In the local
        network the application stays as it is."""
        pub = get(pub_id)
        if pub.protocol != "http":
            raise HTTPException(422, tr("A TCP or UDP port has no paths that could be closed."))
        wanted = rules(body, paths.of(rt.store, adapters(), pub))
        groups = checked_groups(body.path_groups) if paths.after_sign_in(wanted) else []
        if wanted == pub.paths and groups == pub.path_groups:
            raise HTTPException(409, tr("The paths of this entry are like this already."))
        changed = pub.model_copy(update={"paths": wanted, "path_groups": groups})
        if problem := entry.sign_in_problem(rt.store, adapters(), changed):
            raise HTTPException(422, problem)
        return await job(
            "",
            entry.job_target(pub),
            [
                Step(
                    action="publication.paths",
                    params={
                        "publication": pub.id,
                        "paths": [r.model_dump(mode="json") for r in wanted],
                        "path_groups": groups,
                    },
                )
            ],
            s.user,
        )

    @app.put("/api/publications/{pub_id}/target-certificate")
    async def change_target_check(
        pub_id: str, body: TargetCheck, s: Any = Depends(operator)
    ) -> Any:
        """Check the certificate of a target that speaks HTTPS, against what it shows now or
        the authority given, or no longer check it (`check: none`): a job whose preview
        shows the check before and after, with the fingerprint to compare at the target."""
        pub = get(pub_id)
        if pub.protocol != "http" or not pub.upstream_https:
            raise HTTPException(422, tr("The target of this entry does not answer over HTTPS."))
        if entry.provider(rt.store, adapters()) != "managed":
            raise HTTPException(
                409, tr("Your own reverse proxy checks the target itself; OpsTend does not.")
            )
        wanted = await target_check(pub, body.check, body.authority)
        if pub.upstream_trust is not None and pub.upstream_trust.mark() == wanted.mark():
            raise HTTPException(409, tr("The target is checked like this already."))
        return await job(
            "",
            entry.job_target(pub),
            [
                Step(
                    action="publication.target_certificate",
                    params={"publication": pub.id, "trust": wanted.model_dump(mode="json")},
                )
            ],
            s.user,
        )

    @app.put("/api/publications/{pub_id}/access")
    async def change_access(pub_id: str, body: AccessChoice, s: Any = Depends(operator)) -> Any:
        """Limit a publication to other address ranges, or open it to everyone (`access`
        empty): a job whose preview shows who may open it before and after. Checked like
        publishing: a TCP or UDP port takes IPv4 ranges and opens to everyone only with
        `open_to_everyone`; an administration port open to everyone without sign-in needs
        `admin_port_ok`; of the AI gateway only the port for API keys may be open to
        everyone without sign-in. The sign-in in front stays as it is."""
        pub = get(pub_id)
        if problem := preflight.ranges_problem(body.access):
            raise HTTPException(422, problem)
        ranges = preflight.normal_ranges(body.access)
        if ranges == preflight.normal_ranges(pub.access):
            raise HTTPException(409, tr("Who may open this entry is like this already."))
        layer4 = pub.protocol != "http"
        if layer4 and any(ipaddress.ip_network(r, strict=False).version != 4 for r in ranges):
            raise HTTPException(
                422, tr("A TCP or UDP port can be limited to IPv4 address ranges only.")
            )
        if layer4 and not ranges and not body.open_to_everyone:
            raise HTTPException(
                422,
                tr(
                    "A TCP or UDP port has no sign-in and no certificate: limit it to address "
                    "ranges, or choose explicitly to open it to everyone."
                ),
            )
        changed = pub.model_copy(update={"access": ranges, "public": not ranges})
        guarded = guard.guarded(changed)
        target = pub.endpoint
        if not layer4 and not ranges and not guarded and target.kind == "workload":
            keys_port = ai_keys.public_port(rt, target.workload)
            if keys_port is not None and (target.service, target.port) != keys_port[1:]:
                raise HTTPException(
                    422,
                    tr(
                        "Of the AI gateway only the port for API keys may be open to everyone "
                        "without sign-in; its other ports lead to its management."
                    ),
                )
        port = target.port
        if port in ADMIN_PORTS and not ranges and not guarded and not body.admin_port_ok:
            raise HTTPException(
                422,
                tr(
                    "Port {port} is the way to administer a machine. Open to everyone and "
                    "without a sign-in in front, anyone may try to log in. Limit it to "
                    "address ranges, or choose explicitly to publish it like this.",
                    port=port,
                ),
            )
        if why := entry.plan_problem(rt.store, adapters(), changed):
            raise HTTPException(422, why)
        return await job(
            "",
            entry.job_target(pub),
            [Step(action="publication.access", params={"publication": pub.id, "access": ranges})],
            s.user,
        )

    @app.get("/api/publications/sign-in-groups")
    async def sign_in_groups(_: Any = Depends(viewer)) -> dict[str, Any]:
        """The groups people can be limited to, as the sign-in service lists them.
        `listed` false: it cannot list them (or none runs); groups are typed by name."""
        found = guard.provider(rt.store, adapters())
        if found is None or not any(a.id == guard.GROUPS for a in found.adapter.actions):
            return {"listed": False, "groups": [], "provider": found.workload.name if found else ""}
        try:
            data = await guard.ask(rt, guard.GROUPS, [])
        except Exception:  # the form still works with typed names
            log.warning("the sign-in service did not list its groups", exc_info=True)
            said = tr("{name} could not list its groups now; type their names.",
                      name=found.workload.name)  # fmt: skip
            return {"listed": False, "groups": [], "provider": found.workload.name,
                    "error": said}  # fmt: skip
        names_ = sorted(
            {
                str(g.get("name") if isinstance(g, dict) else g)
                for g in (data if isinstance(data, list) else [])
            }
        )
        return {
            "listed": True,
            "groups": [g for g in names_ if re.fullmatch(GROUP, g)],
            "provider": found.workload.name,
        }

    @app.get("/api/publications/sign-in-source")
    async def sign_in_source(_: Any = Depends(viewer)) -> dict[str, Any]:
        """Check the sign-in provider's Directory synchronization if its adapter reports
        it. This status distinguishes an unsupported check from an unavailable provider.
        No people, credentials or provider logs are returned.
        """
        found = guard.provider(rt.store, adapters(), running=False)
        if found is None:
            return {"state": "unavailable", "provider": None}
        provider = found.workload.id
        if not any(a.id == "source-status" and a.read for a in found.adapter.actions):
            return {"state": "unsupported", "provider": provider}
        try:
            data = await guard.ask(rt, "source-status", [])
        except Exception:
            log.warning("the sign-in service could not report its Directory source", exc_info=True)
            return {"state": "unavailable", "provider": provider}
        if not isinstance(data, dict):
            return {"state": "unavailable", "provider": provider}
        return {
            "state": "reported",
            "provider": provider,
            **{key: data.get(key) if isinstance(data.get(key), bool) else None
               for key in ("configured", "enabled", "connected")},
            "last_sync": str(data["last_sync"])[:40] if isinstance(data.get("last_sync"), str) else None,
            "sync_error": bool(data.get("error")),
        }  # fmt: skip


def checked_groups(groups: list[str]) -> list[str]:
    """The groups a person named, or 422 with how a group is written."""
    bad = [g for g in groups if not re.fullmatch(GROUP, g)]
    if bad:
        raise HTTPException(
            422,
            tr(
                "{group} is not a group name: it is written in lowercase letters, digits, "
                "dots, dashes and underscores, such as family or ops-team.",
                group=bad[0][:64],
            ),
        )
    return sorted(set(groups))


def chosen(choice: SignInChoice) -> SignIn:
    """The sign-in a person chose, or 422 with how a group is written."""
    groups = checked_groups(choice.groups)
    return SignIn(mode=choice.mode, groups=groups if choice.mode == "required" else [])


def _provider_name(rt: Runtime) -> str:
    found = guard.provider(rt.store, dict(rt.adapters()), running=False)
    return found.workload.name if found else ""


def _address_problem(value: str) -> str | None:
    import ipaddress

    try:
        ipaddress.IPv4Address(value.strip())
    except ValueError:
        return tr("{value} is not an IPv4 address, such as 203.0.113.7.", value=value[:60])
    return None
