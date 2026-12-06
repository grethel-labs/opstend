"""The secrets slot: where the secrets of applications live.

- **builtin** (default): sealed with the cluster's data key in the replicated state.
- **managed**: OpenBao, run by OpsTend as an application on a host you choose.
- **external**: your own OpenBao or HashiCorp Vault.

The way into OpenBao (its address, the certificate to trust and OpsTend's AppRole) and,
in automatic mode, its unseal key shares are OpsTend's own secrets: they stay in the
built-in store, so restoring OpenBao never needs OpenBao. So do the secrets of whatever
fills the slot itself.

**Unsealing** after a restart of OpenBao: automatically by OpsTend (convenient; whoever
takes over a controller can open OpenBao too), or by a person (the shares are shown
once when OpenBao is set up; afterwards OpsTend only passes on what a person types and
keeps nothing). A sealed OpenBao is an incident: until it is unsealed, applications
cannot start or change, and the page lists which ones wait.

Moving the secrets between the built-in store and OpenBao is a job, both ways.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from opstend import openbao, webtls
from opstend.core.jobs import Job, JobState, StepState
from opstend.i18n import tr
from opstend.secrets import HELD_OUTSIDE, outside_path

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.secrets")

CONFIG = "secrets.provider"  # store meta
CREDENTIALS = "openbao-approle"
SHARES = "openbao-unseal"
SHOW_ONCE = "openbao-unseal-once"
TLS_SETTING = "tls_key"


class Settings(BaseModel):
    provider: Literal["builtin", "managed", "external"] = "builtin"
    address: str = Field(default="", max_length=300)
    ca_pem: str = Field(default="", max_length=20000)
    workload: str = ""  # managed: the application that runs it
    unseal: Literal["auto", "manual", "external"] = "auto"
    shares: int = Field(default=1, ge=1, le=10)
    threshold: int = Field(default=1, ge=1, le=10)
    # Application secrets go to OpenBao (after it was set up and the move was done).
    active: bool = False


def load(rt: Runtime) -> Settings:
    raw = rt.store.meta(CONFIG)
    return Settings.model_validate_json(raw) if raw else Settings()


async def save(rt: Runtime, settings: Settings) -> None:
    await rt.write({"op": "meta", "key": CONFIG, "value": settings.model_dump_json()})


def _credentials(rt: Runtime) -> dict[str, str]:
    try:
        return dict(json.loads(rt.vault.reveal(CREDENTIALS)))
    except KeyError:
        return {}


_clients: dict[str, openbao.Client] = {}


def client(rt: Runtime, settings: Settings | None = None) -> openbao.Client | None:
    """OpenBao, signed in as OpsTend, or None while the slot is built in."""
    settings = settings or load(rt)
    if settings.provider == "builtin" or not settings.address:
        return None
    creds = _credentials(rt)
    key = f"{settings.address}|{creds.get('role_id')}|{len(settings.ca_pem)}"
    found = _clients.get(key)
    if found is None:
        found = openbao.Client(
            settings.address,
            settings.ca_pem,
            role_id=creds.get("role_id", ""),
            secret_id=creds.get("secret_id", ""),
        )
        _clients.clear()
        _clients[key] = found
    return found


def providers(rt: Runtime) -> set[str]:
    """Applications that fill the secrets slot: their own secrets stay built in."""
    adapters = rt.adapters()
    out = set()
    for doc in rt.store.list("workload"):
        adapter = adapters.get(doc.get("adapter") or "")
        if adapter is not None and "secrets" in adapter.provides:
            out.add(f"workload/{doc['id']}")
    return out


def router(rt: Runtime) -> Any:
    """For `Vault.outside`: OpenBao's client for the secrets of applications, when
    they go there.
    """

    def outside(owner: str) -> openbao.Client | None:
        if not owner.startswith("workload/") or owner in providers(rt):
            return None
        settings = load(rt)
        return client(rt, settings) if settings.active else None

    return outside


# -- what the page shows ---------------------------------------------------------------


def overview(rt: Runtime) -> dict[str, Any]:
    settings = load(rt)
    docs = [d for d in rt.store.list("secret") if str(d.get("owner", "")).startswith("workload/")]
    held = sum(1 for d in docs if d.get("held") == HELD_OUTSIDE)
    state: dict[str, Any] = {
        **settings.model_dump(exclude={"ca_pem"}),
        "has_credentials": bool(_credentials(rt)),
        "secrets": {"applications": len(docs), "in_openbao": held, "built_in": len(docs) - held},
        "shares_to_show": rt.store.get("secret", SHOW_ONCE) is not None,
        "status": None,
        "problem": "",
        "waiting": waiting(rt) if held else [],
    }
    bao = client(rt, settings)
    if bao is not None:
        try:
            status = bao.status()
            state["status"] = status.__dict__
        except openbao.Unavailable as exc:
            state["problem"] = str(exc)
    return state


def waiting(rt: Runtime) -> list[str]:
    """Names of the applications whose secrets are in OpenBao."""
    owners = {
        str(d["owner"]).removeprefix("workload/")
        for d in rt.store.list("secret")
        if d.get("held") == HELD_OUTSIDE
    }
    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
    return sorted(names.get(o, o) for o in owners)


# -- setting up ------------------------------------------------------------------------


def server_certificate(address: str) -> tuple[str, str]:
    """A certificate of its own for OpenBao, and its key. OpsTend trusts exactly this
    certificate; it is not from the cluster's authority, so the container that holds
    the key can never pass for a node.
    """
    cert, key = webtls.make([address])
    return cert.decode(), key.decode()


async def initialize(rt: Runtime, settings: Settings) -> dict[str, Any]:
    """A new OpenBao: shares, OpsTend's AppRole, the KV store; then the root token is
    given up. In automatic mode the shares are kept; in manual mode they wait to be
    shown once to a person.
    """
    bao = openbao.Client(settings.address, settings.ca_pem)
    status = await answering(bao)
    if status.initialized:
        raise RuntimeError(tr("This OpenBao was set up before; OpsTend cannot take it over."))
    shares, root = await asyncio.to_thread(bao.initialize, settings.shares, settings.threshold)
    # Kept before anything else can go wrong: without them this OpenBao is lost.
    await _put_inside(rt, SHOW_ONCE, json.dumps(shares), "OpenBao: unseal key shares")
    for share in shares[: settings.threshold]:
        await asyncio.to_thread(bao.unseal, share)
    # Unsealed is not yet ready: its storage elects itself leader first.
    until = time.monotonic() + 90
    while not await asyncio.to_thread(bao.active):
        if time.monotonic() > until:
            raise openbao.Unavailable("OpenBao did not become ready after unsealing")
        await asyncio.sleep(2)
    bao.token = root
    try:
        role_id, secret_id = await asyncio.to_thread(bao.set_up)
        await asyncio.to_thread(bao.revoke_self)
    except openbao.Unavailable:
        # Without OpsTend's AppRole this OpenBao is of no use; its keys neither.
        await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
        raise
    creds = json.dumps({"role_id": role_id, "secret_id": secret_id})
    await _put_inside(rt, CREDENTIALS, creds, "OpenBao: OpsTend's AppRole")
    if settings.unseal == "auto":
        await _put_inside(rt, SHARES, json.dumps(shares), "OpenBao: unseal key shares")
        await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
    # Only now does OpenBao fill the slot: a set-up that failed leaves it as it was.
    await save(rt, settings)
    return {"shares": settings.shares, "threshold": settings.threshold}


async def answering(bao: openbao.Client, wait: float = 120.0) -> openbao.Status:
    """OpenBao's status, once it answers: a port can be open before the server is."""
    until = time.monotonic() + wait
    while True:
        try:
            return await asyncio.to_thread(bao.status)
        except openbao.Unavailable:
            if time.monotonic() > until:
                raise
            await asyncio.sleep(3)


async def _put_inside(rt: Runtime, secret_id: str, value: str, label: str) -> None:
    doc = rt.vault.inside(secret_id, value, label=label, owner="secrets")
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": doc})


async def show_once(rt: Runtime) -> list[str]:
    """The shares of manual mode, once; afterwards OpsTend has no copy."""
    try:
        shares = list(json.loads(rt.vault.reveal(SHOW_ONCE)))
    except KeyError as exc:
        raise LookupError(tr("The unseal keys were shown already.")) from exc
    await rt.write({"op": "delete", "kind": "secret", "id": SHOW_ONCE})
    return shares


# -- unsealing -------------------------------------------------------------------------


def watch_sync(rt: Runtime) -> None:
    """On the leader: unseal by itself in automatic mode; otherwise tell people."""
    settings = load(rt)
    bao = client(rt, settings)
    if bao is None:
        return
    try:
        status = bao.status()
    except openbao.Unavailable as exc:
        log.warning("OpenBao: %s", exc)
        return
    if not status.initialized or not status.sealed or settings.unseal != "auto":
        return
    try:
        shares = list(json.loads(rt.vault.reveal(SHARES)))
    except KeyError:
        return
    for share in shares:
        status = bao.unseal(share)
        if not status.sealed:
            log.info("OpenBao unsealed by OpsTend")
            return


def waits_for_a_person(rt: Runtime) -> list[str] | None:
    """The applications waiting while OpenBao is sealed and only a person can open it;
    None when nothing waits.
    """
    settings = load(rt)
    if settings.unseal == "auto" or not settings.active:
        return None
    bao = client(rt, settings)
    if bao is None:
        return None
    try:
        status = bao.status()
    except openbao.Unavailable:
        return None
    return waiting(rt) if status.sealed else None


# -- moving the secrets ----------------------------------------------------------------


async def move(rt: Runtime, to: str) -> dict[str, Any]:
    """Move every secret of an application into OpenBao (`to="openbao"`) or back into
    the built-in store. Returns what changed, for the way back.
    """
    settings = load(rt)
    bao = client(rt, settings)
    if bao is None:
        raise RuntimeError(tr("OpenBao is not set up."))
    keep = providers(rt)
    moved: list[str] = []
    for doc in rt.store.list("secret"):
        owner = str(doc.get("owner", ""))
        if not owner.startswith("workload/") or owner in keep:
            continue
        outside = doc.get("held") == HELD_OUTSIDE
        if to == "openbao" and not outside:
            value = rt.vault.open(doc["id"], doc["sealed"])
            path = outside_path(doc["id"], owner)
            await asyncio.to_thread(bao.write, path, value)
            new = {k: v for k, v in doc.items() if k != "sealed"} | {
                "held": HELD_OUTSIDE,
                "path": path,
            }
        elif to == "builtin" and outside:
            value = await asyncio.to_thread(bao.read, doc["path"])
            new = rt.vault.inside(doc["id"], value, label=doc["label"], owner=owner)
        else:
            continue
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": new})
        moved.append(doc["id"])
    await save(rt, settings.model_copy(update={"active": to == "openbao"}))
    if to == "builtin":
        for doc_id in moved:
            doc = rt.store.get("secret", doc_id) or {}
            await asyncio.to_thread(bao.delete, outside_path(doc_id, str(doc.get("owner", ""))))
    return {"moved": moved, "to": to}


def where(rt: Runtime) -> str:
    """Where the secrets of applications are now."""
    docs = [
        d
        for d in rt.store.list("secret")
        if str(d.get("owner", "")).startswith("workload/")
        and str(d.get("owner")) not in providers(rt)
    ]
    if not docs:
        return "none"
    if all(d.get("held") == HELD_OUTSIDE for d in docs):
        return "openbao"
    if any(d.get("held") == HELD_OUTSIDE for d in docs):
        return "mixed"
    return "builtin"


# -- access per node -------------------------------------------------------------------

GRANT = "secret_grant"  # store: what a person allowed a node beyond its applications
NODES = "secrets.nodes"  # store meta: {"ready": bool, "problem": str, "at": …}
AREA = r"[a-z0-9][a-z0-9_.-]{0,40}(/[a-z0-9][a-z0-9_.-]{0,40}){0,4}/?"


# Steps that start an application's containers on the host in their `host` parameter,
# which need not be its host yet: the target of a move, of a recovery, a deployment.
STARTS_ON_HOST = frozenset({"workload.deploy", "workload.move", "workload.recover"})


def starting(rt: Runtime) -> set[tuple[str, str]]:
    """(host, application) for every host that starts an application's containers right
    now without being its host (yet): a step of a running job that names the host, or a
    sandbox recorded before it runs. Both are in the replicated state and end with the
    job, also when it fails or a new leader takes over.
    """
    from opstend.workloads.backups import KIND, SANDBOX

    out: set[tuple[str, str]] = set()
    for job in rt.store.list("job"):
        if job.get("state") not in (JobState.RUNNING, JobState.VERIFYING):
            continue
        for step in job.get("steps") or []:
            params = step.get("params") or {}
            if step.get("state") == StepState.RUNNING and step.get("action") in STARTS_ON_HOST:
                if params.get("host") and params.get("workload"):
                    out.add((str(params["host"]), str(params["workload"])))
    for doc in rt.store.list(SANDBOX):
        host = (doc.get("sandbox") or {}).get("host_id")
        if host and doc.get("workload"):
            out.add((str(host), str(doc["workload"])))
    for doc in rt.store.list(KIND):
        host = (doc.get("sandbox") or {}).get("host_id")
        if host and doc.get("workload_id"):
            out.add((str(host), str(doc["workload_id"])))
    return out


def automatic(rt: Runtime, node_id: str, started: set[tuple[str, str]] | None = None) -> list[str]:
    """What a node may read by itself: the secrets of the applications on its machine,
    and of those its machine starts right now (`starting`: a move or a recovery to it, a
    sandbox) - before they live there, and no longer once the job is over unless they
    stayed. A sandbox of an application reads that application's secrets.
    """
    node = rt.store.get("node", node_id) or {}
    host = node.get("host_id")
    if not host:
        return []
    started = starting(rt) if started is None else started
    live = {d["id"]: d for d in rt.store.list("workload") if d.get("state") != "removed"}
    here = {i for i, d in live.items() if d.get("host_id") == host}
    here |= {i for h, i in started if h == host and i in live}
    here |= {str(live[i]["sandbox_of"]) for i in here if live[i].get("sandbox_of") in live}
    return sorted(f"apps/{i}/" for i in here)


def grants(rt: Runtime, node_id: str | None = None) -> list[dict[str, Any]]:
    found = rt.store.list(GRANT)
    return sorted(
        (g for g in found if node_id is None or g["node"] == node_id),
        key=lambda g: (g["node"], g["area"]),
    )


def access(rt: Runtime) -> list[dict[str, Any]]:
    """Every node: what it may read by itself, what was granted, and why."""
    names = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("workload")}
    started = starting(rt)
    out = []
    for node in sorted(rt.store.list("node"), key=lambda n: n.get("name", n["id"])):
        own = automatic(rt, node["id"], started)
        out.append(
            {
                "node": node["id"],
                "name": node.get("name", node["id"]),
                "external": (node.get("labels") or {}).get("external") == "yes",
                "applications": [names.get(p.split("/")[1], p) for p in own],
                "grants": grants(rt, node["id"]),
            }
        )
    return out


def node_policy(rt: Runtime, node_id: str, started: set[tuple[str, str]] | None = None) -> str:
    given = grants(rt, node_id)
    read = automatic(rt, node_id, started) + [g["area"] for g in given if g["access"] == "read"]
    write = [g["area"] for g in given if g["access"] == "write"]
    return openbao.node_rules(read, write)


def cluster_ca(rt: Runtime) -> str:
    if rt.identity is None:
        return ""
    path = rt.identity.path("ca.crt")
    return path.read_text() if path.exists() else ""


RESYNC_S = 3600
# On the leader: node id -> (when, digest of what was written to OpenBao for it).
_synced: dict[str, tuple[float, str]] = {}


def sync_nodes(rt: Runtime) -> str:
    """On the leader: every node's role and policy in OpenBao as they should be now.
    Returns a problem in words, or "".
    """
    settings = load(rt)
    bao = client(rt, settings)
    ca = cluster_ca(rt)
    if bao is None or not settings.active or not ca:
        return ""
    try:
        wanted = {n["id"] for n in rt.store.list("node")}
        present = set(bao.nodes())
        now = time.monotonic()
        started = starting(rt)
        for node_id in sorted(wanted):
            rules = node_policy(rt, node_id, started)
            digest = hashlib.sha256(f"{settings.address}\0{ca}\0{rules}".encode()).hexdigest()
            done = _synced.get(node_id)
            # Every write is stored and audited by OpenBao: only what changed, what is
            # missing there, and once an hour everything, so a change made there by hand
            # does not stay.
            if node_id in present and done and done[1] == digest and now - done[0] < RESYNC_S:
                continue
            bao.set_node(node_id, ca, rules)
            _synced[node_id] = (now, digest)
        for gone in present - wanted:
            bao.forget_node(gone)
            _synced.pop(gone, None)
    except openbao.Unavailable as exc:
        _synced.clear()
        return str(exc)
    return ""


def read_as_node(rt: Runtime, path: str) -> str:
    """On a node: read one secret from OpenBao with this node's own certificate."""
    settings = load(rt)
    if rt.identity is None or settings.provider == "builtin":
        raise openbao.Unavailable("this node has no way into OpenBao")
    me = rt.config.node.id
    bao = openbao.as_node(
        settings.address,
        settings.ca_pem,
        me,
        str(rt.identity.path("node.crt")),
        str(rt.identity.path("node.key")),
    )
    return bao.read(path)


def nodes_ready(rt: Runtime) -> bool:
    """Whether OpenBao knows every node, so nodes can read their secrets themselves."""
    return bool(json.loads(rt.store.meta(NODES) or "{}").get("ready"))


# On the leader: the jobs whose step starts an application on a host right now.
_starting_jobs: set[str] = set()


async def follow_job(rt: Runtime, job: Job) -> None:
    """On the leader, whenever a job is saved: when a step that starts an application on
    a host (`STARTS_ON_HOST`) begins, that host's node may read the application's secrets
    at once; when it ends - done, failed, rolled back - the access goes again at once,
    unless the application now lives there.
    """
    under_way = job.state in (JobState.RUNNING, JobState.VERIFYING) and any(
        s.state == StepState.RUNNING and s.action in STARTS_ON_HOST for s in job.steps
    )
    if under_way == (job.id in _starting_jobs):
        return
    if under_way:
        _starting_jobs.add(job.id)
    else:
        _starting_jobs.discard(job.id)
    await keep_nodes(rt)


async def keep_nodes(rt: Runtime) -> None:
    """On the leader: sync the access of nodes and remember whether that works."""
    settings = load(rt)
    if not settings.active:
        state = {"ready": False, "problem": ""}
    else:
        problem = await asyncio.to_thread(sync_nodes, rt)
        state = {"ready": not problem, "problem": problem}
    before = json.loads(rt.store.meta(NODES) or "{}")
    if {k: before.get(k) for k in state} != state:
        await rt.write({"op": "meta", "key": NODES, "value": json.dumps(state)})
