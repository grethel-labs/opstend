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

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "proxmox.adopt_on_node"
PORT = 8006
COMMAND = "proxmox-token"
DECLINED = ("rejected", "cancelled")
FAILED = ("failed", "rolled_back")


def target(host_id: str) -> str:
    return f"proxmox/{host_id}"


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
    """Linux hosts that run Proxmox VE and are not part of a Proxmox system yet."""
    return [
        h
        for h in store.list("host")
        if h.get("platform") == "linux"
        and ((h.get("facts") or {}).get("proxmox") or "")
        and not covered(store, h)
    ]


def twins(store: Store) -> set[str]:
    """Proxmox nodes that are a Linux host OpsTend manages as well: the same address."""
    linux = {h.get("address") for h in store.list("host") if h.get("platform") == "linux"}
    return {
        h["id"]
        for h in store.list("host")
        if h.get("platform") == "proxmox" and h.get("address") in linux
    }


def step(host: dict[str, Any]) -> Step:
    return Step(
        action=ACTION,
        params={
            "host": host["id"],
            "address": host["address"],
            "version": str((host.get("facts") or {}).get("proxmox") or ""),
        },
    )


def _last(rt: Runtime, host_id: str) -> Job | None:
    found = [j for j in rt.engine.list() if j.target == target(host_id)]
    return max(found, key=lambda j: j.created_at, default=None)


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """One proposal per Proxmox VE server that OpsTend runs on but does not use as such.
    A person who declined is not asked again; a job that failed waits for a person."""
    if rt.demo:
        return []
    out = []
    for host in candidates(rt.store):
        last = _last(rt, host["id"])
        if last is not None and (last.state in DECLINED or last.state not in TERMINAL):
            continue
        name = str(host.get("name") or host["id"])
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
    return Job(
        title=tr("Add the Proxmox VE on {host}", host=name),
        category="system",
        target=target(host_id),
        steps=[step(host)],
        requested_by=user,
        idempotency_key=target(host_id),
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
        return [params, host.get("address"), (host.get("facts") or {}).get("proxmox")]

    def _host(self, params: dict[str, Any]) -> dict[str, Any]:
        host = self.rt.store.get("host", params["host"])
        if host is None or step(host).params != params:
            raise JobError(tr("The target changed after the preview. Create a new preview."))
        return host

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        host = self._host(params)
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
        if covered(rt.store, host):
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

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        host = self.rt.store.get("host", params["host"]) or {}
        return covered(self.rt.store, host)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # Nothing is stored before the token worked; the token on the machine is replaced
        # by the next try.
        return None
