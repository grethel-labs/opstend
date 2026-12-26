"""API for network sources: list them, add one of any kind with its own fields, remove it."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, SecretStr

from opstend.core.jobs import Context, Job, JobError
from opstend.i18n import tr
from opstend.network import modules as network_modules
from opstend.network import unifi_firewall
from opstend.network.sources import Problem, SourceError, problem_of
from opstend.network.sources import registry as source_types
from opstend.network.unifi_firewall import PolicyChange, PolicyError
from opstend.onboarding import scan

if TYPE_CHECKING:
    from opstend.runtime import Runtime

HOST = re.compile(r"^[A-Za-z0-9.:\[\]-]{1,253}$")
CHECK_TIMEOUT = 60.0


class CertificateQuestion(BaseModel):
    url: str = Field(max_length=300)


class NewSource(BaseModel):
    type: str = Field(pattern=f"^({'|'.join(source_types.TYPES)})$")
    name: str = Field(min_length=1, max_length=60)
    site: str = Field(default="default", min_length=1, max_length=60)
    values: dict[str, str | int | bool] = Field(default_factory=dict, max_length=20)
    secrets: dict[str, SecretStr] = Field(default_factory=dict, max_length=5)
    # The certificate fingerprint the person confirmed (HTTPS sources).
    fingerprint: str | None = Field(default=None, max_length=200)


def problem_text(problem: Problem) -> str:
    """What went wrong, in the reader's language."""
    return {
        Problem.UNREACHABLE: tr("The device does not answer at this address."),
        Problem.SIGN_IN: tr("The device refused the sign-in. Check user and password or key."),
        Problem.PERMISSION: tr("Signed in, but the account may not read what OpsTend needs."),
        Problem.CERTIFICATE: tr("The device's certificate is not the one you confirmed."),
        Problem.ANSWER: tr("The device answered with something OpsTend does not understand."),
    }[problem]


def split_url(url: str) -> tuple[str, str, int]:
    """(scheme, host, port) of an address a person entered: http or https, nothing else."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as exc:
        raise HTTPException(422, tr("Enter an address like https://192.0.2.1")) from exc
    host = parts.hostname or ""
    if parts.scheme not in ("http", "https") or not HOST.fullmatch(host) or parts.username:
        raise HTTPException(422, tr("Enter an address like https://192.0.2.1"))
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    @app.get("/api/network/sources")
    async def list_sources(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Every network source (UniFi, SNMP, OPNsense, OpenWrt, MikroTik, Linux routers, the
        firewall of each Proxmox system): where it comes from (`origin`: `app`, `file`,
        `router` or `proxmox`), what it reads and can
        change, and how its last read went (`ok`, `problem`, `gaps`, `counts`, `since`).
        Secrets are never part of the answer."""
        return network_modules.overview(rt)

    @app.get("/api/network/source-types")
    async def source_kinds(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """The kinds of network source that can be added, with the standard each uses, what
        it reads and changes, how it was tested and the fields to fill in."""
        return [kind.as_dict() for kind in source_types.types().values()]

    @app.post("/api/network/sources/certificate")
    async def source_certificate(
        body: CertificateQuestion, _: Any = Depends(admin)
    ) -> dict[str, str]:
        """The SHA-256 fingerprint of the certificate at an `https://` address, for the person
        to compare with the one the device shows before anything is sent to it."""
        scheme, host, port = split_url(body.url)
        if scheme != "https":
            raise HTTPException(422, tr("Only an https:// address has a certificate."))
        if rt.demo:
            return {"fingerprint": "5E:0F:" + ":".join(["B2"] * 30)}
        try:
            fp, _pem = await scan.certificate_fingerprint(host, port, timeout=10)
        except (OSError, TimeoutError) as exc:
            raise HTTPException(409, problem_text(Problem.UNREACHABLE)) from exc
        return {"fingerprint": fp}

    @app.post("/api/network/sources", status_code=201)
    async def add_source(body: NewSource, s: Any = Depends(admin)) -> dict[str, Any]:
        """Add a network source. OpsTend first reads it once with what was entered (and, for
        `https://`, only with the certificate whose fingerprint the person confirmed); the
        secrets are stored sealed only when that worked. Answers 422 with the reason
        otherwise."""
        kinds = source_types.types()
        kind = kinds[body.type]
        fields = {f.key: f for f in kind.fields}
        secrets = {k: v.get_secret_value() for k, v in body.secrets.items() if v.get_secret_value()}
        unknown = [k for k in [*body.values, *secrets] if k not in fields]
        wrong = [k for k in secrets if fields.get(k) and fields[k].kind != "secret"]
        wrong += [k for k in body.values if fields.get(k) and fields[k].kind == "secret"]
        if unknown or wrong:
            raise HTTPException(
                422, tr("Unknown fields: {fields}", fields=", ".join(sorted(unknown + wrong)))
            )
        empty = source_types.missing(kind, body.values, secrets)
        if empty:
            labels = ", ".join(str(fields[k].label) for k in empty)
            raise HTTPException(422, tr("Please fill in: {fields}", fields=labels))
        source_id = f"{body.type}-{source_types.slug(body.name)}"
        if rt.store.get(network_modules.STORED, source_id) is not None:
            raise HTTPException(409, tr("A network source with this name exists already."))
        pem = None
        url = str(body.values.get("url", ""))
        if kind.https:
            scheme, host, port = split_url(url)
            if body.type == "unifi" and "api_key" in secrets and scheme != "https":
                raise HTTPException(422, tr("Enter an address like https://192.0.2.1"))
            if scheme == "https" and not rt.demo:
                try:
                    fp, pem = await scan.certificate_fingerprint(host, port, timeout=10)
                except (OSError, TimeoutError) as exc:
                    raise HTTPException(422, problem_text(Problem.UNREACHABLE)) from exc
                if not body.fingerprint or fp.upper() != body.fingerprint.strip().upper():
                    raise HTTPException(409, problem_text(Problem.CERTIFICATE))
        counts: dict[str, int] = {}
        try:
            source = source_types.build(
                body.type, source_id, body.name, body.site, dict(body.values), secrets, pem
            )
        except (ValueError, KeyError) as exc:
            raise HTTPException(422, tr("Check the values entered.")) from exc
        try:
            if not rt.demo:
                snap = await asyncio.wait_for(source.snapshot(), CHECK_TIMEOUT)
                counts = network_modules._counts(snap)
        except Exception as exc:  # the reason is told as one of the known problems
            raise HTTPException(422, problem_text(problem_of(exc))) from exc
        finally:
            await source.close()
        capabilities = sorted(source.actions)
        secret_id = f"netsrc-{source_id}" if secrets else ""
        if secrets:
            sealed = rt.vault.seal(
                secret_id, json.dumps(secrets), label=f"{kind.label} {body.name}",
                owner=f"network_source/{source_id}",
            )  # fmt: skip
            await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})
        doc = {
            "id": source_id, "type": body.type, "name": body.name, "site": body.site,
            "values": dict(body.values), "secret_id": secret_id, "cert_pem": pem,
            "capabilities": capabilities,
            "added_by": s.user, "added_at": datetime.now(UTC).isoformat(),
        }  # fmt: skip
        if body.type == "unifi":
            doc["official"] = getattr(source, "official", False)
        await rt.write({"op": "put", "kind": network_modules.STORED, "id": source_id, "data": doc})
        if rt.demo:
            status = json.loads(rt.store.meta(network_modules.STATUS) or "{}")
            status[source_id] = {
                "id": source_id, "type": body.type, "name": body.name, "site": body.site,
                "origin": "app", "ok": True, "problem": None, "gaps": [], "counts": counts,
                "capabilities": capabilities,
                "since": doc["added_at"],
            }  # fmt: skip
            rt.store.set_meta(network_modules.STATUS, json.dumps(status, sort_keys=True))
        rt.audit.record(s.user, "network.source.add", f"network_source/{source_id}",
                        detail={"type": body.type})  # fmt: skip
        rt.publish({"type": "tick"})
        return {"id": source_id, "counts": counts}

    @app.get("/api/network/sources/{source_id}/firewall-api")
    async def firewall_api(source_id: str, _: Any = Depends(admin)) -> dict[str, Any]:
        """What a network source's controller serves for its firewall (UniFi: from its own
        API document): which paths and methods, and whether OpsTend could change policies
        there. Reads only."""
        found = next((s for s in network_modules.sources(rt) if s.id == source_id), None)
        if found is None:
            raise HTTPException(404, tr("There is no such network source."))
        probe = getattr(found, "firewall_api", None)
        if probe is None:
            raise HTTPException(409, tr("This source cannot say what its firewall offers."))
        return dict(await probe())

    async def policy_job(source_id: str, body: PolicyChange, s: Any) -> Job:
        if rt.demo:
            raise HTTPException(409, tr("The demo has no UniFi console."))
        try:
            return await unifi_firewall.build(rt, source_id, body, s.user)
        except PolicyError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (SourceError, httpx.HTTPError) as exc:
            raise HTTPException(502, problem_text(problem_of(exc))) from exc

    @app.get("/api/network/sources/{source_id}/firewall/policies")
    async def own_policies(source_id: str, _: Any = Depends(admin)) -> list[dict[str, Any]]:
        """The firewall policies OpsTend made on a UniFi console, with the ids to remove
        them by."""
        if rt.demo:
            return []
        try:
            found = unifi_firewall.source_of(rt, source_id)
            names = {str(z["id"]): str(z.get("name") or z["id"]) for z in await found.zones()}
            return [
                {"id": p["id"], "name": p.get("name"), "enabled": p.get("enabled"),
                 "index": p.get("index"), "text": unifi_firewall.line(p, names)}
                for p in await found.policies() if unifi_firewall.is_ours(p)
            ]  # fmt: skip
        except PolicyError as exc:
            raise HTTPException(404, str(exc)) from exc
        except (SourceError, httpx.HTTPError) as exc:
            raise HTTPException(502, problem_text(problem_of(exc))) from exc

    @app.post("/api/network/sources/{source_id}/firewall/jobs")
    async def policy_job_of(source_id: str, body: PolicyChange, s: Any = Depends(admin)) -> Any:
        """Prepare a job that adds firewall policies on a UniFi console, from addresses or
        networks of the site to others, or removes policies OpsTend made (`remove`: their
        ids). It does NOT run: a person approves the preview. Addresses in several zones
        become one policy per pair of zones."""
        job = await policy_job(source_id, body, s)
        try:
            return dump(await rt.engine.preview(job))
        except JobError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/network/sources/{source_id}/firewall/check")
    async def policy_check(source_id: str, body: PolicyChange, s: Any = Depends(admin)) -> Any:
        """Whether such a job could be prepared, and its preview, without preparing it."""
        job = await policy_job(source_id, body, s)
        ctx = Context(job=job, store=rt.store, log=lambda m: None)
        params = job.steps[0].params
        try:
            effect = await unifi_firewall.UnifiFirewall(rt).preview(params, ctx)
        except JobError as exc:
            raise HTTPException(422, str(exc)) from exc
        return dump({"source": params["source"], "effect": effect})

    @app.delete("/api/network/sources/{source_id}")
    async def remove_source(source_id: str, s: Any = Depends(admin)) -> dict[str, bool]:
        """Remove a network source added in the web app, with its sealed secrets. What only it
        reported disappears with the next read. Sources from the configuration file are
        removed there."""
        doc = rt.store.get(network_modules.STORED, source_id)
        if doc is None:
            raise HTTPException(
                404, tr("Not found (sources from the configuration file are removed there).")
            )
        await rt.write({"op": "delete", "kind": network_modules.STORED, "id": source_id})
        if doc.get("secret_id"):
            await rt.write({"op": "delete", "kind": "secret", "id": doc["secret_id"]})
        rt.audit.record(s.user, "network.source.remove", f"network_source/{source_id}")
        rt.publish({"type": "tick"})
        return {"removed": True}
