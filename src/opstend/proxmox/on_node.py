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
`opstend proxmox-token` modifies the role to all of them and makes a new token under a
new name, while the earlier one keeps working. The job checks that the answer is about
the same Proxmox system, stores the new token at once, reads the role back with it, and
only then removes the earlier token (`opstend proxmox-token --prune <name>`). One job per
Proxmox system, run by the agent of one of its nodes; only where OpsTend added that
system with its own token: a token a person made is not touched. It always waits for a
person: it gives OpsTend more privileges.

Once added, the Proxmox node and the Linux host are one machine. Its packages are then
reported twice (by the agent and by the Proxmox API); only the agent's count, because only
the agent installs them (`twins`).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from opstend.core import machines
from opstend.core.host_names import name_of
from opstend.core.jobs import Context, Job, JobError, Step
from opstend.core.store import Store
from opstend.i18n import said, tr
from opstend.onboarding.proxmox import ROLE, TOKEN_NAME, own_token

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTION = "proxmox.adopt_on_node"
PORT = 8006
COMMAND = "proxmox-token"
# Only a person says no. A cancelled job was withdrawn by OpsTend (its reason was gone,
# or the target changed after the preview): nobody said no, so it may be asked again.
DECLINED = ("rejected",)
FAILED = ("failed", "rolled_back")


def target(host_id: str) -> str:
    return f"proxmox/{host_id}"


def update_key(cluster: str) -> str:
    """The key of the job that updates the role: one per Proxmox system (its nodes share
    the role), and apart from the adoption's, so that a declined adoption does not hide
    it."""
    return f"proxmox-role/{cluster}"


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
            and own_token(str(doc.get("token_id") or ""))
            and any(urlsplit(str(u)).hostname == address for u in doc.get("urls", []))
        ):
            return doc
    return None


def node_of(store: Store, host_id: str) -> tuple[str, str] | None:
    """The (cluster, node name) of the Linux host `host_id` in its own Proxmox system,
    when OpsTend runs on a Proxmox VE server: only when exactly one system of its own and
    one of that system's nodes are this machine (#929)."""
    host = store.get("host", host_id) or {}
    address = host.get("address")
    if host.get("platform") != "linux" or not (host.get("facts") or {}).get("proxmox"):
        return None
    clusters = [
        str(doc.get("cluster"))
        for doc in store.list("integration")
        if doc.get("type") == "proxmox"
        and own_token(str(doc.get("token_id") or ""))
        and any(urlsplit(str(u)).hostname == address for u in doc.get("urls", []))
    ]
    if len(clusters) != 1:
        return None
    prefix = f"pve:{clusters[0]}:node:"
    nodes = [
        node.removeprefix(prefix)
        for node, linux in machines.pairs(store.list("host")).items()
        if linux == host_id and node.startswith(prefix)
    ]
    return (clusters[0], nodes[0]) if len(nodes) == 1 else None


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
    """Proxmox nodes that are a Linux host OpsTend manages as well (`core.machines`)."""
    return set(machines.pairs(store.list("host")))


def belongs(store: Store, doc: dict[str, Any], found: dict[str, Any]) -> bool:
    """Whether what the root command answered is about the Proxmox system `doc`: the same
    cluster (or none), and a node of it."""
    if (found.get("cluster") or None) != (doc.get("corosync") or None):
        return False
    node = str(found.get("node") or "")
    if not node:
        return False
    known = store.get("host", f"pve:{doc.get('cluster')}:node:{node}") is not None
    return known or (not doc.get("corosync") and node == doc.get("name"))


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
    found = [j for j in rt.engine.list() if j.idempotency_key == target(host_id)]
    return max(found, key=lambda j: j.created_at, default=None)


def _last_update(rt: Runtime, cluster: str) -> Job | None:
    found = [j for j in rt.engine.list() if j.idempotency_key == update_key(cluster)]
    return max(found, key=lambda j: j.created_at, default=None)


def _declined(last: Job | None) -> bool:
    """A person said no. A job that waits or runs is still proposed: the reconciler keeps
    it, and withdraws a system job that a round no longer proposes."""
    return last is not None and last.state in DECLINED


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """One proposal per Proxmox VE server that OpsTend runs on but does not use as such,
    and one per Proxmox system whose role OpsTend lacks privileges in. A person who
    declined is not asked again; a job that failed waits for a person. A job that waits or
    runs is proposed again each round, or the reconciler would withdraw it."""
    if rt.demo:
        return []
    out = []
    systems: set[str] = set()
    for host in sorted(candidates(rt.store), key=lambda h: str(h["id"])):
        name = name_of(rt.store, str(host["id"]))
        if covered(rt.store, host):
            doc = own(rt.store, host)
            cluster = str((doc or {}).get("cluster") or "")
            if doc is None or cluster in systems:
                continue  # one proposal per Proxmox system, from its first node
            systems.add(cluster)
            if not _declined(_last_update(rt, cluster)):
                system = str(doc.get("name") or cluster)
                out.append({
                    "target": target(host["id"]),
                    "title": tr("Update OpsTend's privileges on {host}", host=system),
                    "reason": tr(
                        "OpsTend's agent on {host} updates the role OpsTend to all "
                        "privileges, as decided; no password is needed",
                        host=name,
                    ),
                    "steps": [step(host, role=True)],
                    "key": update_key(cluster),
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
        if _declined(last):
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
    name = name_of(rt.store, host_id)
    doc = own(rt.store, host) if covered(rt.store, host) else None
    if doc is not None:
        cluster = str(doc.get("cluster") or "")
        return Job(
            title=tr("Update OpsTend's privileges on {host}", host=str(doc.get("name") or cluster)),
            category="system",
            target=target(host_id),
            steps=[step(host, role=True)],
            requested_by=user,
            idempotency_key=update_key(cluster),
        )
    return Job(
        title=tr("Add the Proxmox VE on {host}", host=name),
        category="system",
        target=target(host_id),
        steps=[step(host)],
        requested_by=user,
        idempotency_key=target(host_id),
    )


def parse(stdout: str, role: bool = False) -> dict[str, Any]:
    """What `opstend proxmox-token` printed: checked before anything is used. Updating
    the role needs only the token (and where it was made, `belongs`)."""
    try:
        found = json.loads(stdout)
    except ValueError as exc:
        raise JobError(tr("The host's agent gave no readable answer.")) from exc
    if not isinstance(found, dict):
        raise JobError(tr("The host's agent gave no readable answer."))
    needed = ("token_id", "secret") if role else ("token_id", "secret", "node", "version", "pem")
    for key in needed:
        if not isinstance(found.get(key), str) or not found[key]:
            raise JobError(tr("The host's agent gave no readable answer."))
    if not own_token(found["token_id"]):
        raise JobError(tr("The host's agent gave no readable answer."))
    if not role and "BEGIN CERTIFICATE" not in found["pem"]:
        raise JobError(tr("The host's agent gave no readable answer."))
    return dict(found)


def token_name(token_id: str) -> str:
    return token_id.partition("!")[2]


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
                "it was added, which also makes OpsTend a new API token; OpsTend stores it "
                "encrypted, checks the role with it, and only then removes the earlier token",
                host=name_of(self.rt.store, str(params["host"])),
                address=params["address"],
                privileges=", ".join(lacking(self.rt.store, host)) or "-",
            )
        return tr(
            "Add Proxmox VE {version} on {host} ({address}) as a Proxmox system: its agent "
            "creates the role OpsTend, the user opstend@pve and its API token, and OpsTend "
            "keeps only the token, encrypted",
            version=params["version"],
            host=name_of(self.rt.store, str(params["host"])),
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
                    reason=_last_line(answer.stderr),
                )
            )
        if doc is not None:
            found = parse(answer.stdout, role=True)
            if not belongs(rt.store, doc, found):
                raise JobError(
                    tr(
                        "The root command answered for another Proxmox system than {name}; "
                        "OpsTend stored nothing and keeps its earlier token.",
                        name=str(doc.get("name") or doc.get("cluster")),
                    )
                )
            return {"integration": doc["id"], "missing": await self._renew(doc, found, runner)}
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
        # Stored and checked: earlier tokens a failed try may have left can go.
        try:
            await _prune(runner, token_name(found["token_id"]))
        except JobError as exc:
            raise JobError(
                tr(
                    "The Proxmox system was added, but {reason}. Remove the tokens of "
                    "opstend@pve other than {token} under Datacenter → Permissions → API "
                    "Tokens.",
                    reason=said(exc),
                    token=token_name(found["token_id"]),
                )
            ) from exc
        # The token itself stays in the vault: the job shows where it came from.
        return {"integration": result.get("integration"), "summary": summary}

    async def _renew(self, doc: dict[str, Any], found: dict[str, Any], runner: Any) -> list[str]:
        """The new token in the place of the earlier one, which still works until the end;
        then the role, read back with it, and the earlier token removed. Returns what the
        role still lacks."""
        from opstend.adapters.proxmox import Proxmox
        from opstend.network.sources.proxmox_firewall import problem_text
        from opstend.proxmox.role import missing

        rt = self.rt
        name = token_name(found["token_id"])
        suffix = name.removeprefix(TOKEN_NAME).lstrip("-")
        secret_id = f"pve-token-{doc['cluster']}" + (f"-{suffix}" if suffix else "")
        # Stored at once: from here on, the token is not lost whatever fails.
        sealed = rt.vault.seal(
            secret_id, found["secret"], label=f"Proxmox {doc['cluster']}",
            owner=f"integration/{doc['id']}",
        )  # fmt: skip
        await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})
        try:
            # One write: the token id and its secret change together. Every node then
            # makes its client again, with the new token.
            renewed = {
                **doc,
                "token_id": found["token_id"],
                "secret_id": secret_id,
                "token_renewed_at": datetime.now(UTC).isoformat(),
            }
            await rt.write({"op": "put", "kind": "integration", "id": doc["id"], "data": renewed})
            if doc.get("secret_id") and doc["secret_id"] != secret_id:
                await rt.write({"op": "delete", "kind": "secret", "id": doc["secret_id"]})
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
            await _prune(runner, name)
            await rt.write({"op": "meta", "key": role_key(str(doc["cluster"])),
                            "value": json.dumps({"missing": absent})})  # fmt: skip
        except Exception as exc:
            reason = said(exc) if isinstance(exc, JobError) else problem_text(exc)
            raise JobError(
                tr(
                    "OpsTend's Proxmox token was replaced, but the job did not finish: "
                    "{reason}. Run the job again.",
                    reason=reason,
                )
            ) from exc
        return absent

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        host = self.rt.store.get("host", params["host"]) or {}
        if params.get("role"):
            return not result.get("missing") and not lacking(self.rt.store, host)
        return covered(self.rt.store, host)

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        # Nothing to undo: OpsTend's earlier token keeps working until the new one is
        # stored and checked, and only then is it removed. A run that fails leaves at most
        # an unused token on the machine, which the next run removes.
        return None


def _last_line(text: str) -> str:
    return (text.strip().splitlines() or ["?"])[-1][:300]


async def _prune(runner: Any, keep: str) -> None:
    """The second fixed root call: OpsTend's tokens but `keep` are removed."""
    from opstend.workloads.plan import OPSTEND

    answer = await runner.run([OPSTEND, COMMAND, "--prune", keep], check=False, timeout=120)
    if answer.code != 0:
        raise JobError(
            tr(
                "OpsTend could not remove its earlier API tokens on this machine: {reason}",
                reason=_last_line(answer.stderr),
            )
        )
