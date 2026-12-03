"""API of the public entry: the slot itself and the publications (see opstend.entry).

Everything that changes what the internet reaches is a job with a preview that a person
approves. An entry is either open to everyone or limited to address ranges; it never
asks people to sign in.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from opstend.core.jobs import Job, Step
from opstend.core.models import Publication, PublicationState
from opstend.entry import caddy, preflight
from opstend.entry import service as entry
from opstend.i18n import tr
from opstend.workloads import manager
from opstend.workloads.models import Environment, Workload

if TYPE_CHECKING:
    from opstend.runtime import Runtime

URL = r"^https://[A-Za-z0-9.\-]+(:\d{1,5})?(/[A-Za-z0-9._~/\-]*)?$"


class Install(BaseModel):
    """Run the public entry on a host."""

    model_config = ConfigDict(extra="forbid")
    host: str = Field(max_length=200)
    acme_directory: str = Field(default=caddy.LETS_ENCRYPT, pattern=URL, max_length=300)
    acme_email: str = Field(default="", max_length=200, pattern=r"^([^@\s]+@[^@\s]+)?$")
    acme_root: str = Field(default="", max_length=20000)
    public_addresses: list[str] = Field(default_factory=list, max_length=4)


class External(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


class NewPublication(BaseModel):
    """Publish one port of an application under a host name."""

    model_config = ConfigDict(extra="forbid")
    workload: str = Field(max_length=100)
    service: str = Field(max_length=60)
    port: int = Field(ge=1, le=65535)
    hostname: str = Field(min_length=1, max_length=253)
    # Address ranges that may open it (such as the VPN and the local network). Empty:
    # anyone.
    access: list[str] = Field(default_factory=list, max_length=32)
    # acme: from the entry's certificate authority. internal: from Caddy's own
    # authority, for names that are not public.
    certificate: Literal["acme", "internal"] = "acme"
    max_upload_mb: int = Field(default=1024, ge=1, le=102400)


class Preflight(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hostname: str = Field(min_length=1, max_length=253)
    certificate: Literal["acme", "internal"] = "acme"


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    interactive: Callable[..., Any],
) -> None:
    def adapters() -> dict[str, Any]:
        return dict(rt.adapters())

    async def job(title: Any, target: str, steps: list[Step], user: str, reason: str = "") -> Any:
        from opstend.api.app import dump

        created = await rt.engine.preview(
            Job(title=str(title), category="network", target=target, steps=steps,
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
        return [dump(entry.shown(rt.store, p, known)) for p in entry.publications(rt.store)]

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

    @app.post("/api/public-entry")
    async def install(body: Install, request: Request, s: Any = Depends(interactive)) -> Any:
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
                        host=host.get("name", body.host),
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
            "status_path": entry.new_status_path(),
        }
        if found:
            # Both entries serve the same names with certificates of the same authority.
            first = found[0].settings
            for key in ("acme_directory", "acme_email", "acme_root"):
                settings[key] = first.get(key, settings[key])
        request_ = manager.InstallRequest(
            adapter=entry.ADAPTER,
            id=wid,
            name=str(tr("Public entry")) if wid == "entry" else f"{tr('Public entry')} 2",
            host=body.host,
            environment=Environment.PRODUCTION,
            settings=settings,
        )
        return await request.app.state.install_with(
            request_, s, [Step(action="entry.apply", params={})]
        )

    @app.delete("/api/public-entry/{workload_id}")
    async def remove(workload_id: str, s: Any = Depends(interactive)) -> Any:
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
    async def use_external(body: External, s: Any = Depends(interactive)) -> dict[str, Any]:
        """Say that a reverse proxy of your own is the public entry (or no longer).
        OpsTend then only lists, for each public entry, the host name and where to send
        its requests, and counts those applications as reached from the internet.
        """
        if body.enabled and entry.entries(rt.store, adapters()):
            raise HTTPException(409, tr("OpsTend runs the entry itself. Remove it first."))
        await rt.write(
            {"op": "meta", "key": entry.PROVIDER, "value": "external" if body.enabled else ""}
        )
        rt.audit.record(s.user, "entry.external", "entry/public", detail={"enabled": body.enabled})
        return entry.overview(rt.store, adapters())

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
            "ports": [] if w.listen_all else entry.offered(w),
            "publications": [p for p in listed() if p["workload_id"] == workload_id],
        }

    @app.post("/api/publications/preflight")
    async def check(body: Preflight, _: Any = Depends(operator)) -> dict[str, Any]:
        """Check a host name before publishing: is it valid and free, does it point to
        the entry, do ports 80 and 443 answer. Each failed check says what to do. Nothing
        changes.
        """
        from opstend.api.app import dump

        name = body.hostname.strip().lower()
        found = await entry.checks(rt.entry_ctx(), name, body.certificate)
        return {
            "hostname": name,
            "ok": not preflight.blocking(found),
            "checks": dump([c.dump() for c in found]),
        }

    @app.post("/api/publications")
    async def publish(body: NewPublication, s: Any = Depends(operator)) -> Any:
        """Publish a port of an application under a host name: the previewed job, which
        a person approves. Checks that block (see `/api/publications/preflight`) refuse
        it with what to do; warnings are part of the job's reason.
        """
        if entry.provider(rt.store, adapters()) == "none":
            raise HTTPException(
                409, tr("There is no public entry. Set one up under Settings, System services.")
            )
        doc = rt.store.get("workload", body.workload)
        if doc is None or doc.get("state") in entry.GONE:
            raise HTTPException(404, tr("Application not found"))
        w = Workload.model_validate(doc)
        name = body.hostname.strip().lower()
        found = await entry.checks(rt.entry_ctx(), name, body.certificate)
        failed = preflight.blocking(found)
        if failed:
            raise HTTPException(422, " ".join(f"{c.text} {c.todo}".strip() for c in failed))
        try:
            document = entry.document(
                rt.store,
                w,
                service=body.service,
                port=body.port,
                hostname=name,
                access=body.access,
                certificate=body.certificate,
                max_upload_mb=body.max_upload_mb,
                user=s.user,
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        warnings = [f"{c.text} {c.todo}".strip() for c in found if not c.ok]
        return await job(
            tr("Publish {app} under {hostname}", app=w.name, hostname=name),
            f"workload/{w.id}",
            [
                Step(
                    action="publication.publish",
                    params={"publication": document["id"], "document": document},
                )
            ],
            s.user,
            reason=" ".join(warnings)
            or str(tr("The name points to the entry, and its ports answer.")),
        )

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
            f"workload/{pub.workload_id}" if pub.workload_id else f"service/{pub.service_id}",
            [Step(action="publication.withdraw", params={"publication": pub.id})],
            s.user,
        )

    @app.post("/api/publications/{pub_id}/restore")
    async def restore(pub_id: str, s: Any = Depends(operator)) -> Any:
        """Serve a withdrawn name again: the previewed job, which a person approves."""
        pub = get(pub_id)
        if pub.state == PublicationState.LIVE:
            raise HTTPException(409, tr("This entry is live already."))
        found = await entry.checks(rt.entry_ctx(), pub.hostname, pub.certificate, exclude=pub.id)
        failed = preflight.blocking(found)
        if failed:
            raise HTTPException(422, " ".join(f"{c.text} {c.todo}".strip() for c in failed))
        return await job(
            "",
            f"workload/{pub.workload_id}",
            [Step(action="publication.publish", params={"publication": pub.id})],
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
            f"workload/{pub.workload_id}" if pub.workload_id else f"service/{pub.service_id}",
            [Step(action="publication.remove", params={"publication": pub.id})],
            s.user,
        )


def _address_problem(value: str) -> str | None:
    import ipaddress

    try:
        ipaddress.IPv4Address(value.strip())
    except ValueError:
        return str(tr("{value} is not an IPv4 address, such as 203.0.113.7.", value=value[:60]))
    return None
