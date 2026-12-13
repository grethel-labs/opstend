"""A machine OpsTend manages as a Linux host that is a Proxmox VE server: noticed and
added as a Proxmox system by OpsTend itself, without anybody's root password.

The Linux agent reports the version of `pve-manager` (`Facts.proxmox`). Self-management
then proposes one job of the policy category `system`: the host's agent runs the fixed
root command `opstend proxmox-token` (`hostside`), which creates on that machine exactly
what an adoption with the root login creates - the role `OpsTend`, the user
`opstend@pve` and its API token with the same privileges - and returns the token with the
certificate the Proxmox API presents, read from `/etc/pve`. That certificate is pinned:
it came from the machine over the agent's own channel, not from a first contact. The
token is checked by reading the inventory and stored encrypted, like after an adoption
with the root login (`api.onboarding_api.save_proxmox`).

The same job brings OpsTend's role up to date when the security scan found it short of
the privileges OpsTend is given (`proxmox.role`, store meta `proxmox.role.<cluster>`):
`opstend proxmox-token` modifies the role to all of them, which also replaces the token;
the new token takes the old one's place in the same Proxmox system. Only where OpsTend
added that system with its own token: a token a person made is not touched.

Once added, the Proxmox node and the Linux host are one machine. Its packages are then
reported twice (by the agent and by the Proxmox API); only the agent's count, because only
the agent installs them (`twins`).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.core.jobs import TERMINAL, Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.onboarding.proxmox import ROLE, TOKEN_NAME, USER

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "proxmox.adopt_on_node"
PORT = 8006
COMMAND = "proxmox-token"
DECLINED = ("rejected", "cancelled")
FAILED = ("failed", "rolled_back")


def target(host_id: str) -> str:
    return f"proxmox/{host_id}"


def update_key(host_id: str) -> str:
    """The key of the job that updates the role: its own, so that a declined adoption
    does not hide it."""
    return f"{target(host_id)}/role"


def role_key(cluster: str) -> str:
    """Store meta: what OpsTend's role in this Proxmox system lacks, as the last scan
    found it (`{"missing": [...]}`)."""
    return f"proxmox.role.{cluster}"


def own(store: Store, host: dict[str, Any]) -> dict[str, Any] | None:
    """The Proxmox system that includes this machine, if OpsTend added it with its own
    token (the token `opstend proxmox-token` replaces)."""
    address = host.get("address")
    for doc in store.list("integration"):
        if (
            doc.get("type") == "proxmox"
            and doc.get("token_id") == f"{USER}!{TOKEN_NAME}"
            and any(urlsplit(str(u)).hostname == address for u in doc.get("urls", []))
        ):
            return doc
    return None


def lacking(store: Store, host: dict[str, Any]) -> list[str]:
    """The privileges OpsTend's role lacks on the Proxmox system of this machine."""
    doc = own(store, host)
    if doc is None:
        return []
    found = json.loads(store.meta(role_key(str(doc.get("cluster")))) or "{}")
    return [str(p) for p in found.get("missing") or []]


def covered(store: Store, host: dict[str, Any]) -> bool:
    """Whether a Proxmox system that OpsTend knows already includes this machine."""
    address = host.get("address")
    for doc in store.list("integration"):
        if doc.get("type") == "proxmox" and any(
            urlsplit(str(u)).hostname == address for u in doc.get("urls", [])
        ):
            return True
    return any(
        h.get("platform") == "proxmox" and h.get("address") == address for h in store.list("host")
    )


def candidates(store: Store) -> list[dict[str, Any]]:
    """Linux hosts that run Proxmox VE and are not part of a Proxmox system yet, or are
    part of one OpsTend added whose role lacks privileges."""
    return [
        h
        for h in store.list("host")
        if h.get("platform") == "linux"
        and ((h.get("facts") or {}).get("proxmox") or "")
        and (not covered(store, h) or lacking(store, h))
    ]


def twins(store: Store) -> set[str]:
    """Proxmox nodes that are a Linux host OpsTend manages as well: the same address."""
    linux = {h.get("address") for h in store.list("host") if h.get("platform") == "linux"}
    return {
        h["id"]
        for h in store.list("host")
        if h.get("platform") == "proxmox" and h.get("address") in linux
    }


def step(host: dict[str, Any], role: bool = False) -> Step:
    params: dict[str, Any] = {
        "host": host["id"],
        "address": host["address"],
        "version": str((host.get("facts") or {}).get("proxmox") or ""),
    }
    if role:
        params["role"] = True
    return Step(action=ACTION, params=params)


def _last(rt: Runtime, host_id: str) -> Job | None:
    found = [
        j
        for j in rt.engine.list()
        if j.target == target(host_id) and j.idempotency_key != update_key(host_id)
    ]
    return max(found, key=lambda j: j.created_at, default=None)


def _last_update(rt: Runtime, host_id: str) -> Job | None:
    found = [j for j in rt.engine.list() if j.idempotency_key == update_key(host_id)]
    return max(found, key=lambda j: j.created_at, default=None)


def _waits(last: Job | None) -> bool:
    """A person declined it, or it is under way."""
    return last is not None and (last.state in DECLINED or last.state not in TERMINAL)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """One proposal per Proxmox VE server that OpsTend runs on but does not use as such.
    A person who declined is not asked again; a job that failed waits for a person."""
    if rt.demo:
        return []
    out = []
    for host in candidates(rt.store):
        name = str(host.get("name") or host["id"])
        if covered(rt.store, host):
            last = _last_update(rt, host["id"])
            if not _waits(last):
                out.append({
                    "target": target(host["id"]),
                    "title": tr("Update OpsTend's privileges on {host}", host=name),
                    "reason": tr(
                        "OpsTend's agent on {host} updates the role OpsTend to all "
                        "privileges, as decided; no password is needed",
                        host=name,
                    ),
                    "steps": [step(host, role=True)],
                    "key": update_key(host["id"]),
                    # More rights for OpsTend always wait for a person, whatever the
                    # automation settings say; the preview names the privileges added.
                    "ask": True,
                    "rule": tr(
                        "It gives OpsTend more privileges, so it always waits for your "
                        "approval, whatever the automation settings say"
                    ),
                })  # fmt: skip
            continue
        last = _last(rt, host["id"])
        if _waits(last):
            continue
        out.append({
            "target": target(host["id"]),
            "title": tr("Add the Proxmox VE on {host}", host=name),
            "reason": tr(
                "{host} runs Proxmox VE {version}. Added as a Proxmox system, OpsTend sees and "
                "runs its VMs and containers. OpsTend's agent on it creates the role and API "
                "token itself, with the same privileges as an adoption with the root login; "
                "no password is needed",
                host=name,
                version=step(host).params["version"],
            ),
            "steps": [step(host)],
            "key": target(host["id"]),
            "ask": last is not None and last.state in FAILED,
        })  # fmt: skip
    return out


def job(rt: Runtime, host_id: str, user: str) -> Job:
    host = rt.store.get("host", host_id)
    if host is None or host not in candidates(rt.store):
        raise JobError(tr("This host is not a Proxmox VE server that OpsTend can add."))
    name = str(host.get("name") or host_id)
    role = covered(rt.store, host)
    return Job(
        title=tr("Update OpsTend's privileges on {host}", host=name)
        if role
        else tr("Add the Proxmox VE on {host}", host=name),
        category="system",
        target=target(host_id),
        steps=[step(host, role=role)],
        requested_by=user,
        idempotency_key=update_key(host_id) if role else target(host_id),
    )


def parse(stdout: str) -> dict[str, Any]:
    """What `opstend proxmox-token` printed: checked before anything is used."""
    try:
        found = json.loads(stdout)
    except ValueError as exc:
        raise JobError(tr("The host's agent gave no readable answer.")) from exc
    for key in ("token_id", "secret", "node", "version", "pem"):
        if not isinstance(found.get(key), str) or not found[key]:
            raise JobError(tr("The host's agent gave no readable answer."))
    if "BEGIN CERTIFICATE" not in found["pem"]:
        raise JobError(tr("The host's agent gave no readable answer."))
    return dict(found)


class AdoptOnNode:
    """Add the Proxmox VE of a host OpsTend manages, through its agent."""

    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        host = store.get("host", params["host"]) or {}
        found = [params, host.get("address"), (host.get("facts") or {}).get("proxmox")]
        return [*found, lacking(store, host)] if params.get("role") else found

    def _host(self, params: dict[str, Any]) -> dict[str, Any]:
        host = self.rt.store.get("host", params["host"])
        if host is None or step(host, bool(params.get("role"))).params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return host

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        host = self._host(params)
        if params.get("role"):
            return tr(
                "Give the role OpsTend on {host} ({address}) every privilege, as decided "
                "(missing now: {privileges}): its agent runs the same root command as when "
                "it was added, which also replaces OpsTend's API token; OpsTend keeps only "
                "the new token, encrypted",
                host=str(host.get("name") or params["host"]),
                address=params["address"],
                privileges=", ".join(lacking(self.rt.store, host)) or "-",
            )
        return tr(
            "Add Proxmox VE {version} on {host} ({address}) as a Proxmox system: its agent "
            "creates the role OpsTend, the user opstend@pve and its API token, and OpsTend "
            "keeps only the token, encrypted",
            version=params["version"],
            host=str(host.get("name") or params["host"]),
            address=params["address"],
        )

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        from opstend.api.onboarding_api import save_proxmox
        from opstend.onboarding.proxmox import Facts
        from opstend.workloads.plan import OPSTEND

        rt = self.rt
        host = self._host(params)
        doc = own(rt.store, host) if params.get("role") else None
        if params.get("role") and doc is None:
            raise JobError(
                tr("OpsTend did not add the Proxmox system of this machine with its own token.")
            )
        if not params.get("role") and covered(rt.store, host):
            raise JobError(tr("This machine is already part of a Proxmox system OpsTend knows."))
        runner = rt.host_runner(params["host"])
        if runner is None:
            raise JobError(tr("OpsTend's agent on this host does not answer."))
        answer = await runner.run([OPSTEND, COMMAND], check=False, timeout=120)
        if answer.code != 0:
            raise JobError(
                tr(
                    "The host's agent could not create the API token: {reason}",
                    reason=(answer.stderr.strip().splitlines() or ["?"])[-1][:300],
                )
            )
        found = parse(answer.stdout)
        if doc is not None:
            if found["token_id"] != doc.get("token_id"):
                raise JobError(tr("The host's agent gave no readable answer."))
            return {"integration": doc["id"], "missing": await self._renew(doc, found)}
        facts = Facts(
            version=found["version"],
            node=found["node"],
            cluster=found.get("cluster") or None,
            members=list(found.get("members") or []),
        )
        url = f"https://{params['address']}:{PORT}"
        result, summary = await save_proxmox(
            rt,
            facts,
            url,
            found["pem"],
            (found["token_id"], found["secret"]),
            str(host.get("site") or "default"),
        )
        # The token itself stays in the vault: the job shows where it came from.
        return {"integration": result.get("integration"), "summary": summary}

    async def _renew(self, doc: dict[str, Any], found: dict[str, Any]) -> list[str]:
        """The new token in the place of the old one, which the root command removed;
        then the role, read back with it. Returns what the role still lacks."""
        from datetime import UTC, datetime

        from opstend.adapters.proxmox import Proxmox
        from opstend.proxmox.role import missing

        rt = self.rt
        sealed = rt.vault.seal(
            doc["secret_id"],
            found["secret"],
            label=f"Proxmox {doc['cluster']}",
            owner=f"integration/{doc['id']}",
        )
        await rt.write({"op": "put", "kind": "secret", "id": doc["secret_id"], "data": sealed})
        # A changed document: every node makes its client again, with the new token.
        renewed = {**doc, "token_renewed_at": datetime.now(UTC).isoformat()}
        await rt.write({"op": "put", "kind": "integration", "id": doc["id"], "data": renewed})
        rt.refresh_integrations()
        urls = [str(u) for u in doc.get("urls", [])]
        client = Proxmox(
            urls[0],
            found["token_id"],
            found["secret"],
            cluster=str(doc["cluster"]),
            cert_pem=doc.get("cert_pem"),
            fallback_urls=urls[1:],
        )
        try:
            role = await client.get(f"/access/roles/{ROLE}")
        finally:
            await client.close()
        absent = sorted(missing(role if isinstance(role, dict) else {}))
        await rt.write({"op": "meta", "key": role_key(str(doc["cluster"])),
                        "value": json.dumps({"missing": absent})})  # fmt: skip
        return absent

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        host = self.rt.store.get("host", params["host"]) or {}
        if params.get("role"):
            return not result.get("missing") and not lacking(self.rt.store, host)
        return covered(self.rt.store, host)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # Nothing is stored before the token worked; the token on the machine is replaced
        # by the next try.
        return None
