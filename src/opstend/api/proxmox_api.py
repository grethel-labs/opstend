"""API for Proxmox clusters: overview, joining nodes into a cluster, and HA per guest."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.core.jobs import Job, JobError, Step
from opstend.core.models import Guest
from opstend.demo import proxmox as demo
from opstend.i18n import said, tr, trn
from opstend.onboarding.proxmox import Admin, Facts, ProxmoxAdminError
from opstend.onboarding.tasks import Progress
from opstend.proxmox import cluster, firewall, firewall_confirm, firewall_job, firewall_named
from opstend.proxmox.firewall_write import Change, ChangeError
from opstend.workloads.reviews.rules import in_person

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.proxmox")


class ClusterRequest(BaseModel):
    name: str = Field(max_length=15)
    founder: str  # integration id
    members: list[str] = Field(min_length=1, max_length=31)  # integration ids that join
    passwords: dict[str, SecretStr]  # integration id -> root password, used once


class HaChange(BaseModel):
    enable: bool


def routes(
    app: FastAPI,
    rt: Runtime,
    viewer: Callable[..., Any],
    operator: Callable[..., Any],
    admin: Callable[..., Any],
    dump: Callable[[Any], Any],
) -> None:
    @app.get("/api/proxmox")
    async def overview(_: Any = Depends(viewer)) -> list[dict[str, Any]]:
        """Connected Proxmox clusters: nodes, quorum, votes and highly available guests."""
        if rt.demo:
            return demo.overview(rt)
        out = []
        for doc in rt.store.list("integration"):
            if doc.get("type") != "proxmox":
                continue
            entry: dict[str, Any] = {
                "id": doc["id"],
                "name": doc["name"],
                "cluster": doc["cluster"],
                "urls": doc["urls"],
            }
            adapter = rt.proxmox_adapter(doc["cluster"])
            if adapter is None:
                entry["error"] = "not loaded yet"
            else:
                try:
                    entry.update(await asyncio.wait_for(adapter.cluster_overview(), 20))
                    entry["guests"] = sum(
                        1
                        for g in rt.fleet().guests()
                        if (g.hypervisor or g.host_id).startswith(f"pve:{doc['cluster']}:")
                    )
                except TimeoutError:
                    entry["error"] = tr("The cluster did not answer in time.")
                except Exception as exc:
                    # Details stay in the log; error texts can carry internal addresses.
                    log.warning("cluster overview of %s failed: %s", doc["cluster"], exc)
                    entry["error"] = tr(
                        "The cluster could not be read ({kind}). Details are in the server log.",
                        kind=type(exc).__name__,
                    )
            out.append(entry)
        return out

    def members(req: ClusterRequest) -> list[dict[str, Any]]:
        ids = [req.founder, *req.members]
        if len(set(ids)) != len(ids):
            raise HTTPException(422, tr("Every node may appear only once."))
        docs = []
        for i in ids:
            doc = rt.store.get("integration", i)
            if doc is None and not rt.demo:
                raise HTTPException(404, tr("Only nodes added in the web app can be joined."))
            if i not in req.passwords:
                raise HTTPException(422, tr("Enter the root password of every node."))
            docs.append(doc or {"id": i})
        return docs

    async def open_members(req: ClusterRequest, docs: list[dict[str, Any]]) -> list[cluster.Member]:
        out = []
        for doc in docs:
            url = doc["urls"][0]
            address = url.split("//", 1)[1].rsplit(":", 1)[0]
            out.append(
                cluster.Member(
                    id=doc["id"],
                    name=doc["name"],
                    address=address,
                    admin=Admin(url, doc.get("cert_pem"), poll=2),
                    password=req.passwords[doc["id"]].get_secret_value(),
                )
            )
        return out

    async def close(found: list[cluster.Member]) -> None:
        for m in found:
            await m.admin.close()

    @app.post("/api/proxmox/preflight")
    async def preflight(req: ClusterRequest, _: Any = Depends(admin)) -> Any:
        """Check whether standalone Proxmox nodes can form a cluster. Root passwords are used for
        the check only.
        """
        docs = members(req)
        if rt.demo:
            return dump(demo.preflight(req.name, [d["id"] for d in docs]))
        found = await open_members(req, docs)
        try:
            for m in found:
                try:
                    await cluster.inspect(m)
                except ProxmoxAdminError as exc:
                    raise HTTPException(409, f"{m.name}: {exc}") from exc
            result = cluster.preflight(found[0], found[1:], req.name)
        finally:
            await close(found)
        return dump({"ok": result.ok, "checks": [c.__dict__ for c in result.checks]})

    @app.post("/api/proxmox/cluster", status_code=202)
    async def form_cluster(req: ClusterRequest, s: Any = Depends(admin)) -> Any:
        """Join standalone Proxmox nodes into one cluster. Returns a task."""
        docs = members(req)

        async def work(progress: Progress) -> dict[str, Any]:
            progress.plan(
                tr("Check all nodes again"),
                tr(
                    "Create the cluster {name} on {node}",
                    name=req.name,
                    node=docs[0].get("name", docs[0]["id"]),
                ),
                *[tr("Join {node}", node=d.get("name", d["id"])) for d in docs[1:]],
                tr("Connect OpsTend to the new cluster"),
            )
            if rt.demo:
                result = await demo.form_cluster(rt, req.name, [d["id"] for d in docs], progress)
            else:
                result = await _form(rt, req, await open_members(req, docs), docs, progress)
            rt.audit.record(
                s.user,
                "proxmox.cluster.create",
                f"integration/{result['integration']}",
                detail={"nodes": len(docs), "name": req.name},
            )
            return result

        return dump(
            rt.tasks.start(
                "proxmox-cluster",
                trn(
                    "Join {n} node into the cluster {name}",
                    "Join {n} nodes into the cluster {name}",
                    n=len(docs),
                    name=req.name,
                    by="n",
                ),
                work,
            )
        )

    def guest_of(guest_id: str) -> Guest:
        doc = rt.store.get("guest", guest_id)
        if doc is None:
            raise HTTPException(404, tr("VM or container not found"))
        return Guest.model_validate(doc)

    @app.get("/api/proxmox/guests/{guest_id:path}/ha")
    async def ha_status(guest_id: str, _: Any = Depends(viewer)) -> Any:
        """Whether a guest can fail over, and what is missing if not."""
        guest = guest_of(guest_id)
        if rt.demo:
            return dump(demo.guest_ha(rt, guest))
        adapter = rt.proxmox_adapter_for(guest.host_id)
        if adapter is None:
            return {
                "available": False,
                "reason": tr("Only Proxmox VMs and containers can be made highly available."),
            }
        overview = await adapter.cluster_overview()
        if not overview["corosync"]:
            return dump(
                {
                    "available": False,
                    "reason": tr(
                        "This Proxmox node is not part of a cluster. Join nodes under Hosts → Proxmox clusters."
                    ),
                }
            )
        facts = await adapter.guest_failover_facts(guest)
        check = cluster.failover_check(
            cluster.disk_storages(facts["config"]), facts["storages"], facts["replicated_to"]
        )
        check.add(
            overview["votes"] >= 3,
            trn(
                "The cluster has {n} vote (3 are needed).",
                "The cluster has {n} votes (3 are needed).",
                n=overview["votes"],
                by="n",
            ),
        )
        return dump(
            {
                "available": True,
                "protected": facts["protected"],
                "state": await adapter.ha_state(guest) if facts["protected"] else None,
                "ready": check.ok,
                "checks": [c.__dict__ for c in check.checks],
            }
        )

    @app.post("/api/proxmox/guests/{guest_id:path}/ha")
    async def change_ha(guest_id: str, body: HaChange, s: Any = Depends(operator)) -> Any:
        """Preview turning high availability of a guest on or off."""
        guest = guest_of(guest_id)
        if body.enable:
            status = await ha_status(guest_id, s)
            if not status.get("available") or not status.get("ready"):
                failed = [c["text"] for c in status.get("checks", []) if not c["ok"]]
                raise HTTPException(409, "; ".join(failed) or str(status.get("reason")))
        action = "pve.ha_enable" if body.enable else "pve.ha_disable"
        created = await rt.engine.preview(
            Job(
                title="",
                category="deploy",
                target=f"guest/{guest.id}",
                requested_by=s.user,
                steps=[Step(action=action, params={"guest": guest.id})],
            )
        )
        created.title = created.steps[0].effect
        await rt.engine._save(created)
        return dump(created)

    def firewall_name(cluster_id: str) -> str:
        """The Proxmox system a name means (a node's name, or the only one there is)."""
        if rt.demo:
            return cluster_id
        try:
            return firewall_job.cluster_of(rt, cluster_id)
        except ChangeError as exc:
            raise HTTPException(404, str(exc)) from exc

    def firewall_client(cluster_id: str) -> Proxmox:
        found = rt.proxmox_adapter(cluster_id)
        if rt.demo or not isinstance(found, Proxmox):
            raise HTTPException(404, tr("OpsTend has no connection to this Proxmox system."))
        return found

    @app.get("/api/proxmox/firewall/{cluster_id}")
    async def firewall_of(cluster_id: str, _: Any = Depends(viewer)) -> Any:
        """The Proxmox firewall of one system: every level with what it holds, as read now."""
        pve = firewall_client(firewall_name(cluster_id))
        try:
            view = await firewall.read(pve)
        except (ProxmoxError, OSError) as exc:
            raise HTTPException(
                502, tr("The Proxmox firewall could not be read: {reason}", reason=said(exc, 200))
            ) from exc
        names = {g.id: g.name for g in rt.fleet().guests()}
        return dump(
            {
                "cluster": cluster_id,
                "scopes": [
                    {
                        "kind": s.kind,
                        "name": s.name,
                        "label": names.get(s.name, s.name),
                        "enabled": s.enabled,
                        "policy_in": s.policy_in,
                        "policy_out": s.policy_out,
                        "nic": s.nic,
                        "rules": [firewall.normal_rule(r) for r in s.rules],
                    }
                    for s in view.scopes
                ],
                "aliases": view.aliases,
                "ipsets": view.ipsets,
                "groups": sorted(view.groups),
                "gaps": view.gaps,
            }
        )

    @app.get("/api/proxmox/firewall-waiting")
    async def firewall_waiting(_: Any = Depends(viewer)) -> Any:
        """The first enablings that wait for a person to say that they get in: the job,
        until when, the hosts to try, and whether OpsTend is done checking (`ready`). Also
        when the Proxmox system does not answer."""
        return dump(firewall_confirm.waiting(rt))

    @app.get("/api/proxmox/firewall-outcomes")
    async def firewall_outcomes(s: Any = Depends(viewer)) -> Any:
        """How the first enablings that waited for a person ended (`on`, `back` with the
        reason, or `unknown`), as far as this account has not said that it saw it."""
        return dump(firewall_confirm.outcomes(rt, s.user))

    @app.post("/api/proxmox/firewall/{cluster_id}/jobs/{job_id}/seen")
    async def firewall_seen(
        cluster_id: str, job_id: str, request: Request, s: Any = Depends(viewer)
    ) -> Any:
        """A person saw how it ended: it is not shown to their account again. Only a person
        signed in to the web app, so that nobody else puts it away for them."""
        if not in_person(request, s):
            raise HTTPException(
                403, tr("Only a person signed in to OpsTend can say that they saw this.")
            )
        try:
            await firewall_confirm.seen(rt, firewall_name(cluster_id), job_id, s.user)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"job": job_id}

    @app.post("/api/proxmox/firewall/{cluster_id}/jobs/{job_id}/confirm")
    async def firewall_confirmed(
        cluster_id: str, job_id: str, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """A person got in with the firewall on (a job with `confirm: person`): OpsTend
        checks once more and then lets go of the host's timer. Only a person signed in to
        the web app, never a token, Zorec or another AI. The answer says that it was heard;
        the job says whether the firewall stayed on."""
        if not in_person(request, s):
            raise HTTPException(
                403, tr("Only a person signed in to OpsTend can say that they get in.")
            )
        try:
            return dump(
                await firewall_confirm.confirm(rt, firewall_name(cluster_id), job_id, s.user)
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/proxmox/firewall/{cluster_id}/jobs")
    async def firewall_job_of(
        cluster_id: str, body: Change, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """Prepare a change of the Proxmox firewall at one level (the datacenter, a node, a
        guest - also one OpsTend did not create). It does NOT run: the preview shows what
        changes rule by rule, and a person approves it. Turning a firewall on for the first
        time keeps the web interface and OpsTend reachable and is taken back by the host
        itself unless it is confirmed: by OpsTend after its checks, or with `confirm: person`
        by a person who says that they get in (the default in the web app). `management` names networks that keep access to
        the hosts, `management_remove` takes some out again: at the first enabling and
        while the firewall is on."""
        job, _seen = await firewall_job_for(cluster_id, body, request, s)
        try:
            return dump(await rt.engine.preview(job))
        except (ChangeError, JobError) as exc:
            raise HTTPException(422, str(exc)) from exc

    async def firewall_job_for(
        cluster_id: str, body: Change, request: Request, s: Any
    ) -> tuple[Job, dict[str, str]]:
        """The job, and when somebody last came from each network."""
        cluster_id = firewall_name(cluster_id)
        firewall_client(cluster_id)
        here = [request.client.host] if request.client else []
        reach, unheard = (
            await firewall_job.reaching(rt, cluster_id) if body.scope != "guest" else ([], [])
        )
        why = {r.network: r.why for r in reach}
        person = s.user if in_person(request, s) else ""
        try:
            signed = firewall_named.sign_ins_of(reach)
            job = firewall_job.build(
                rt, cluster_id, body, s.user, here, why, person, unheard, signed
            )
            return job, {r.network: r.seen for r in reach if r.seen}
        except (ChangeError, JobError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/proxmox/firewall/{cluster_id}/check")
    async def firewall_check(
        cluster_id: str, body: Change, request: Request, s: Any = Depends(operator)
    ) -> Any:
        """Whether a firewall change could be prepared, and its preview - without
        preparing anything (for Zorec's button, before it is offered). `access` says who
        keeps management access with the change made: `networks` with the reason, `offers`
        a person may want to add (networks somebody came from that have no access, and what
        the network sources know), `left_out` public addresses, `unheard` OpsTend's nodes
        that did not say who signed in there, and the `services` of the
        hosts that stay open. `confirm` is who
        confirms the enabling, `confirm_held` why a person cannot yet. Empty for a guest."""
        job, seen = await firewall_job_for(cluster_id, body, request, s)
        params = job.steps[0].params
        action = firewall_job.FirewallWrite(rt)
        try:
            resolved, effect = await action.look(params)
            access = await action.access(params, resolved, seen)
        except (ChangeError, JobError) as exc:
            raise HTTPException(422, str(exc)) from exc
        return dump({"cluster": params["cluster"], "effect": effect, "access": access})


async def _form(
    rt: Runtime,
    req: ClusterRequest,
    found: list[cluster.Member],
    docs: list[dict[str, Any]],
    progress: Progress,
) -> dict[str, Any]:
    founder, joiners = found[0], found[1:]
    result: dict[str, Any] = {}
    try:

        async def check() -> str:
            for m in found:
                await cluster.inspect(m)
            result = cluster.preflight(founder, joiners, req.name)
            if not result.ok:
                raise RuntimeError(
                    "; ".join(c.text for c in result.checks if not c.ok and c.blocking)
                )
            return trn("{n} check passed", "{n} checks passed", n=len(result.checks), by="n")

        await progress.step(0, check)

        async def create() -> str:
            await cluster.create(founder, req.name)
            return tr("{node} is quorate", node=founder.name)

        await progress.step(1, create)
        fingerprint = await cluster.join_info(founder)
        for i, m in enumerate(joiners):

            async def join(member: cluster.Member = m) -> str:
                await cluster.join(founder, member, fingerprint)
                return tr("{node} is online in the cluster", node=member.name)

            await progress.step(2 + i, join)

        async def connect() -> str:
            await founder.admin.login(founder.password)
            facts: Facts = await founder.admin.facts()
            pem = await founder.admin.cluster_ca(facts.node)
            token = await founder.admin.ensure_token()
            from opstend.api.onboarding_api import save_proxmox

            # The new integration replaces the single-node ones; their inventory goes too.
            for d in docs:
                await rt.write({"op": "delete", "kind": "integration", "id": d["id"]})
                if d.get("secret_id"):
                    await rt.write({"op": "delete", "kind": "secret", "id": d["secret_id"]})
                for kind in ("host", "guest", "bridge", "update"):
                    await rt.write(
                        {
                            "op": "replace",
                            "kind": kind,
                            "docs": {},
                            "scope": [f"pve:{d['cluster']}"],
                        }
                    )
            rt.refresh_integrations()
            url = f"https://{founder.address}:8006"
            nonlocal result
            result, summary = await save_proxmox(
                rt, facts, url, pem, token, docs[0].get("site", "default")
            )
            return trn(
                "{n} node behind one connection: {summary}",
                "{n} nodes behind one connection: {summary}",
                n=len(facts.members),
                summary=summary,
                by="n",
            )

        await progress.step(2 + len(joiners), connect)
        return result
    finally:
        for m in found:
            await m.admin.close()
