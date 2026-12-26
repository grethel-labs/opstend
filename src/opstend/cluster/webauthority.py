"""One authority for the web certificates of all nodes (#716), trusted once.

It is not the cluster's authority for the nodes themselves: it signs server
certificates for the web app only, and only for the names and networks written into
its own certificate. The controllers hold its key, like the cluster CA's.

A person turns it on with a job. The nodes then take a certificate of it one after the
other; each keeps the file it was started with, and serves that again as soon as
somebody renews or exchanges it. Certificates of the authority are renewed like the
nodes' own.

A node gets a certificate only for the names the approved job (or, for a node that
joined later, the leader) wrote down for it, so that a node somebody took over cannot
pose as another one.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import ipaddress
import json
import logging
import socket
import ssl
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

# At module level: FastAPI reads the routes' annotations from the module.
from fastapi import HTTPException, Request

from opstend import i18n, webtls
from opstend.cluster import certificates
from opstend.cluster.consensus import Role
from opstend.core import jobs
from opstend.core.models import NodeState
from opstend.i18n import joined, tr
from opstend.secrets import offer, open_sealed, seal_for

if TYPE_CHECKING:
    from fastapi import FastAPI

    from opstend.cluster.peers import Peer
    from opstend.core.jobs import Context
    from opstend.core.store import Store
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.webauthority")

FEATURE = "web-authority"  # from this version on, a node can take such a certificate
KIND, CURRENT = "web_authority", "current"
ACTION = "web.authority"
KEY = "web-ca.key"
TARGET = "cluster/web-authority"
_LOCAL = ["localhost", "127.0.0.1", "::1"]
_WAIT = 30  # seconds a node waits for the authority to reach its copy of the data
EXPIRY_WARNING = timedelta(days=180)  # this long before the authority ends, say so
_WORTH = timedelta(days=7)  # a renewal has to add at least this much
_RETRY = 3600.0  # seconds until a renewal that failed is tried again


def current(store: Store) -> dict[str, Any] | None:
    return store.get(KIND, CURRENT)


def key_path(rt: Runtime) -> Path:
    assert rt.identity is not None  # noqa: S101 - only called on cluster nodes
    return rt.identity.path(KEY)


def _key_for(rt: Runtime, ca_pem: bytes) -> bytes | None:
    """This node's copy of the key, if it is the one of this authority."""
    try:
        pem = key_path(rt).read_bytes()
    except OSError:
        return None
    key = serialization.load_pem_private_key(pem, password=None)
    wanted = x509.load_pem_x509_certificate(ca_pem).public_key()
    same = (serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return pem if key.public_key().public_bytes(*same) == wanted.public_bytes(*same) else None


def own_key(rt: Runtime) -> bytes | None:
    """The authority's key, where there is one and this node holds it."""
    doc = current(rt.store)
    if doc is None or rt.identity is None:
        return None
    return _key_for(rt, doc["ca"].encode())


def store_key(rt: Runtime, pem: bytes) -> None:
    certificates._write(key_path(rt), pem)


# --- what a node says about itself ---------------------------------------------


def _network(address: str, proc: Path = Path("/proc/net")) -> str:
    """The network of the interface that carries this node's address, as
    `address/length`. Read from the kernel's tables: the service may not run `ip`.
    """
    try:
        ip = ipaddress.ip_address(address)
        if ip.version == 4:
            lengths = []
            for line in (proc / "route").read_text().splitlines()[1:]:
                fields = line.split()
                # Networks on a link: no gateway, and not the default route.
                if int(fields[2], 16) == 0 and (mask := int(fields[7], 16)):
                    to, mask = (socket.ntohl(int(fields[1], 16)), socket.ntohl(mask))
                    if int(ip) & mask == to:
                        lengths.append(mask.bit_count())
            return f"{address}/{max(lengths)}" if lengths else ""
        for line in (proc / "if_inet6").read_text().splitlines():
            fields = line.split()
            if int(fields[0], 16) == int(ip):
                return f"{address}/{int(fields[2], 16)}"
    except (OSError, ValueError, IndexError):
        pass
    return ""


async def report(rt: Runtime) -> dict[str, Any] | None:
    """What this node serves on its web port; None where it serves no certificate."""
    own, served = rt.web_certificate_file, rt.web_certificate
    if own is None or served is None or rt.identity is None:
        return None
    try:
        first, pem = own.read_bytes(), served.read_bytes()
        names = webtls.names(first)
    except (OSError, ValueError):
        return None
    doc = current(rt.store)
    return {
        "names": names,
        "network": _network(rt.config.node.address),
        "replaceable": webtls.made_here(first),
        "authority": doc is not None and webtls.issued_by(pem, doc["ca"].encode()),
        # A certificate of an authority that no longer holds: a job has to switch it.
        "outdated": doc is not None
        and served != own
        and not webtls.issued_by(pem, doc["ca"].encode()),
        "fingerprint": webtls.fingerprint(pem),
    }


def reported(body: Any) -> dict[str, Any] | None:
    """The same, as received from another node: only what has the right form."""
    if not isinstance(body, dict) or not isinstance(body.get("names"), list):
        return None
    return {
        "names": [n for n in body["names"][:32] if isinstance(n, str) and 0 < len(n) <= 253],
        "network": str(body.get("network") or "")[:64],
        "replaceable": body.get("replaceable") is True,
        "authority": body.get("authority") is True,
        "outdated": body.get("outdated") is True,
        "fingerprint": str(body.get("fingerprint") or "")[:95],
    }


# --- what a job would do --------------------------------------------------------


def _names_of(node: dict[str, Any], others: list[dict[str, Any]]) -> list[str]:
    """The names and addresses of this node, without any that another node uses."""
    taken = {
        str(n).lower()
        for other in others
        for n in [other.get("address"), *((other.get("web") or {}).get("names") or [])]
        if n
    } - {n.lower() for n in _LOCAL}
    own = str(node.get("address") or "")
    found = [own, *((node.get("web") or {}).get("names") or [])]
    return list(dict.fromkeys(n for n in found if n and (n == own or n.lower() not in taken)))


def plan(
    rt: Runtime, scope: str = "fleet", extra: list[str] | None = None, replace: bool = False
) -> dict[str, Any]:
    """Which names each node would get, what the authority may vouch for, which names
    it cannot cover and which nodes are left out. `new`: a new authority would be made,
    which everybody has to trust.

    The present authority is kept, and so is what people trust, as long as it may vouch
    for the address of every node and for what was asked for.
    """
    all_nodes = [n for n in rt.store.list("node") if n.get("state") != NodeState.LEFT]
    nodes: dict[str, list[str]] = {}
    facts: dict[str, dict[str, Any]] = {}
    left: list[dict[str, str]] = []
    for node in sorted(all_nodes, key=lambda n: str(n["id"])):
        web = node.get("web")
        if FEATURE not in (node.get("features") or []):
            left.append({"node": node["id"], "why": "old"})
        elif web is None:
            left.append({"node": node["id"], "why": "none"})
        elif not web["replaceable"]:
            left.append({"node": node["id"], "why": "own"})
        else:
            others = [n for n in all_nodes if n["id"] != node["id"]]
            nodes[node["id"]] = _names_of(node, others)
            facts[node["id"]] = {"names": nodes[node["id"]], "network": web["network"]}
    entries = webtls.permitted(facts, scope)
    asked = [e.lower() for e in extra or []]
    names = {n for found in nodes.values() for n in found}
    entries += [n for n in asked if n in {x.lower() for x in names} and n not in entries]
    doc = None if replace else current(rt.store)
    new = True
    if doc is not None:
        needed = [str(rt.store.get("node", key)["address"]) for key in nodes]  # type: ignore[index]
        if all(webtls.allowed(n, doc["permitted"]) for n in [*needed, *asked]):
            entries, scope, new = doc["permitted"], doc["scope"], False
    uncovered = sorted(n for n in names if not webtls.allowed(n, entries) and n not in _LOCAL)
    return {
        "scope": scope,
        "new": new,
        "permitted": entries,
        "nodes": {
            key: [n for n in dict.fromkeys([*found, *_LOCAL]) if webtls.allowed(n, entries)]
            for key, found in nodes.items()
        },
        "uncovered": uncovered,
        "left": left,
    }


def published(rt: Runtime, nodes: dict[str, list[str]], new: bool) -> dict[str, list[str]]:
    """The public names that reach the web app of one of these nodes and check it as
    OpsTend's: node id -> publication ids. Their entry has to be told of the new
    certificate, or it refuses the node. `new`: a new authority is made.

    A name that checks exactly the certificate a node says it serves is one, whoever
    confirmed it: only for the leading node does OpsTend know it as its own. A name
    that checks an authority of OpsTend other than the one that holds afterwards, and
    leads to the node, is one too, also when an earlier job did not reach the node.
    """
    # Not at module level: the entry is built on what this module is part of.
    from opstend.entry import service

    if service.provider(rt.store, dict(rt.adapters())) != "managed":
        return {}
    doc = current(rt.store)
    holds = webtls.fingerprint(doc["ca"].encode()) if doc and not new else ""
    found: dict[str, list[str]] = {}
    for pub in service.publications(rt.store):
        trust = pub.upstream_trust
        if pub.state != "live" or not pub.upstream_https or pub.protocol != "http":
            continue
        if trust is None or not trust.checked:
            continue
        host = pub.target.rpartition(":")[0]
        for node_id in sorted(nodes):
            node = rt.store.get("node", node_id) or {}
            web = node.get("web") or {}
            if trust.check == "certificate":
                hit = trust.fingerprint == web.get("fingerprint")
            else:  # one of OpsTend's own authorities
                hit = (
                    trust.check == "authority"
                    and trust.own
                    and trust.fingerprint != holds
                    and host in (node.get("address"), *(web.get("names") or []))
                )
            if hit:
                found.setdefault(node_id, []).append(pub.id)
                break
    return found


def _hostnames(rt: Runtime, found: dict[str, list[str]]) -> list[str]:
    docs = [rt.store.get("publication", p) for ids in found.values() for p in ids]
    return sorted(str(d["hostname"]) for d in docs if d)


def step(rt: Runtime, scope: str, extra: list[str], replace: bool) -> jobs.Step:
    if replace and (doc := current(rt.store)):
        # What somebody asked for before stays asked for.
        extra = sorted({*extra, *doc.get("extra", [])})
    found = plan(rt, scope, extra, replace)
    return jobs.Step(
        action=ACTION,
        params={
            "scope": found["scope"],
            "extra": sorted(extra),
            "replace": replace,
            "new": found["new"],
            "permitted": found["permitted"],
            "nodes": found["nodes"],
            "published": published(rt, found["nodes"], found["new"]),
            jobs.PERSON: True,  # it changes what every browser and program sees
        },
    )


def _scope(scope: str) -> str:
    """What this choice means, in a sentence."""
    if scope == "private":
        return tr(
            "It may vouch for every private network. That is convenient when you grow, but "
            "whoever steals its key can pose as any device in any private network you are in."
        )
    if scope == "exact":
        return tr(
            "It may vouch for your computers as they are now. Every new computer or address "
            "needs a new authority, which everybody has to trust again."
        )
    return tr(
        "It may vouch for the networks and names your computers use now. A new computer "
        "in the same network needs no new confirmation."
    )


def _name(rt: Runtime, node_id: str) -> str:
    """The node's name, for a sentence."""
    return str((rt.store.get("node", node_id) or {}).get("name") or node_id)


def _listed(rt: Runtime, found: list[str]) -> str:
    return joined([_name(rt, node) for node in found])


def describe(rt: Runtime, params: dict[str, Any]) -> str:
    parts = [
        tr(
            "OpsTend gets an authority of its own for the web certificates of: {nodes}. "
            "Browsers warn once more, and programs such as AI clients stop connecting until "
            "they are given the authority's certificate.",
            nodes=_listed(rt, sorted(params["nodes"])),
        ),
        _scope(params["scope"]),
        tr("It may vouch for: {names}", names=", ".join(params["permitted"])),
    ]
    if params["new"] and current(rt.store) is not None:
        parts.append(
            tr(
                "This needs a new authority. Everybody who trusted the present one has to "
                "trust the new one and removes the old one by hand."
            )
        )
    if params["new"]:
        parts.append(
            tr(
                "If more computers will join later: choose all private networks, or give them "
                "names ending in .internal. A new computer's short name is never covered "
                "without a new authority."
            )
        )
    if params["published"]:
        parts.append(
            tr(
                "These published names lead to the web app: {names}. Each is switched to the "
                "new certificate right after its computer and does not answer for a moment.",
                names=", ".join(_hostnames(rt, params["published"])),
            )
        )
    found = plan(rt, params["scope"], params["extra"], params["replace"])
    skipped = sorted(n["node"] for n in found["left"])
    if skipped:
        parts.append(
            tr(
                "These keep their certificate, because they run an older OpsTend or use a "
                "certificate of their own: {nodes}",
                nodes=_listed(rt, skipped),
            )
        )
    return joined(parts, " ")


class Enable:
    name = ACTION
    category = "system"

    def __init__(self, rt: Runtime) -> None:
        self.rt = rt

    def _fresh(self, params: dict[str, Any]) -> None:
        now = step(self.rt, params["scope"], params["extra"], params["replace"]).params
        if now != params:
            raise jobs.JobError(tr("The target changed after the preview. Create a new preview."))

    def fingerprint(self, params: dict[str, Any], store: Store) -> Any:
        doc = current(store)
        return [params, doc and doc["ca"]]

    async def preview(self, params: dict[str, Any], ctx: Context) -> str:
        self._fresh(params)
        return describe(self.rt, params)

    async def run(self, params: dict[str, Any], ctx: Context) -> dict[str, Any]:
        self._fresh(params)
        rt = self.rt
        if not params["nodes"]:
            raise jobs.JobError(tr("No computer can take such a certificate."))
        ca = await _ensure(rt, params)
        failed: list[str] = []
        # The node whose web app a person is most likely looking at comes last.
        for node_id in sorted(params["nodes"], key=lambda n: (n == rt.config.node.id, n)):
            try:
                await _adopt_on(rt, node_id, ca)
                await _republish(rt, node_id, params["published"].get(node_id, []), ca)
                ctx.log(tr("{node} has its new certificate.", node=_name(rt, node_id)))
            except Exception as exc:
                log.warning("%s kept its web certificate: %s", node_id, exc)
                ctx.log(
                    tr(
                        "{node} kept its certificate: {why}",
                        node=_name(rt, node_id),
                        why=i18n.said(exc),
                    )
                )
                failed.append(node_id)
        if len(failed) == len(params["nodes"]):
            raise jobs.JobError(tr("No computer could take the new certificate."))
        if failed:
            return {
                jobs.NOTE: tr(
                    "These computers kept their old certificate: {nodes}. Run this again "
                    "once they answer.",
                    nodes=_listed(rt, failed),
                )
            }
        return {}

    async def verify(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> bool:
        return current(self.rt.store) is not None

    async def rollback(self, params: dict[str, Any], ctx: Context, result: dict[str, Any]) -> None:
        """Nothing to take back: a node that failed kept its certificate."""


async def _republish(rt: Runtime, node_id: str, ids: list[str], ca: bytes) -> None:
    """Have the entry check these names against the authority, now that the node serves a
    certificate of it. If one cannot be switched, the node goes back to what it served
    before, and so do the names already switched.
    """
    if not ids:
        return
    from opstend.entry import service, trust

    action = "publication.target_certificate"
    ctx = rt.entry_ctx()
    switched: list[tuple[str, dict[str, Any]]] = []
    for pub_id in ids:
        doc = rt.store.get("publication", pub_id)
        if doc is None:
            continue
        address = str(doc["target"]).rpartition(":")[0]
        check = trust.of_certificate("authority", trust.one_certificate(ca.decode()), address)
        check.own = True
        params = {"publication": pub_id, "trust": check.model_dump(mode="json")}
        try:
            result = await service.run(ctx, action, params)
            await service.verify(ctx, action, params, result)
        except Exception as exc:
            await _revert_on(rt, node_id)
            for earlier, before in switched:
                try:
                    back = {"publication": earlier, "trust": before}
                    await service.run(ctx, action, back)
                except Exception as again:
                    log.warning("%s still expects the new certificate: %s", earlier, again)
            raise jobs.JobError(
                tr(
                    "The public entry could not be switched for {name}, so the computer "
                    "serves its earlier certificate again: {why}",
                    name=str(doc["hostname"]),
                    why=i18n.said(exc),
                )
            ) from exc
        switched.append((pub_id, doc["upstream_trust"]))


async def _ensure(rt: Runtime, params: dict[str, Any]) -> bytes:
    """The authority for these limits: the present one, or a new one."""
    doc = current(rt.store)
    earlier = None
    if doc is not None and not params["new"]:
        ca = doc["ca"].encode()
        if _key_for(rt, ca) is None:
            raise jobs.JobError(tr("This computer does not hold the key of the authority."))
    else:
        ca, key = webtls.authority(rt.config.cluster.name, params["permitted"])
        earlier = key_path(rt).read_bytes() if key_path(rt).exists() else None
        store_key(rt, key)
    try:
        await _record(rt, ca, params)
    except Exception:
        # Unless it was stored after all, the present authority keeps its key.
        stored = current(rt.store)
        if earlier is not None and (stored is None or stored["ca"] != ca.decode()):
            store_key(rt, earlier)
        raise
    return ca


async def _record(rt: Runtime, ca: bytes, params: dict[str, Any]) -> None:
    await rt.write(
        {
            "op": "put",
            "kind": KIND,
            "id": CURRENT,
            "data": {
                "ca": ca.decode(),
                "permitted": params["permitted"],
                "scope": params["scope"],
                "extra": params["extra"],
                "nodes": params["nodes"],
                # Every node there is now; one that joins later takes a certificate by itself.
                "known": sorted(n["id"] for n in rt.store.list("node")),
            },
        }
    )


async def enroll_new(rt: Runtime) -> None:
    """On the leader: write down the names of nodes that joined since."""
    doc = current(rt.store)
    if doc is None:
        return
    nodes = [n for n in rt.store.list("node") if n.get("state") != NodeState.LEFT]
    added: dict[str, list[str]] = {}
    for node in nodes:
        web = node.get("web")
        if node["id"] in doc["known"] or not web or not web["replaceable"]:
            continue
        others = [n for n in nodes if n["id"] != node["id"]]
        names = [n for n in _names_of(node, others) if webtls.allowed(n, doc["permitted"])]
        if names:
            added[node["id"]] = [*names, *(n for n in _LOCAL if n not in names)]
    doc = current(rt.store)  # read again: a job may have written meanwhile
    if doc is None or not added:
        return
    await rt.write(
        {
            "op": "put",
            "kind": KIND,
            "id": CURRENT,
            "data": {
                **doc,
                "nodes": {**doc["nodes"], **added},
                "known": sorted({*doc["known"], *added}),
                "join": sorted({*doc.get("join", []), *added}),
            },
        }
    )


# --- signing and taking a certificate -------------------------------------------


def sign_for(rt: Runtime, node_id: str, public_pem: bytes) -> bytes:
    """A certificate for this node's new key, for exactly the names written down for it."""
    doc = current(rt.store)
    key = _key_for(rt, doc["ca"].encode()) if doc else None
    if doc is None or key is None:
        raise RuntimeError(tr("This computer does not hold the key of the authority."))
    names = doc["nodes"].get(node_id)
    if not names:
        raise RuntimeError(tr("No names are written down for this computer."))
    public = serialization.load_pem_public_key(public_pem)
    if not isinstance(public, ec.EllipticCurvePublicKey):
        raise ValueError("an EC key is needed")
    return webtls.sign(doc["ca"].encode(), key, public, names)


async def _new_certificate(rt: Runtime, public: bytes) -> bytes:
    doc = current(rt.store)
    assert doc is not None  # noqa: S101 - checked by the caller
    if _key_for(rt, doc["ca"].encode()) is not None:
        return sign_for(rt, rt.config.node.id, public)
    answer = await certificates._ask(
        rt, "/cluster/web-certificate/sign", {"public": public.decode()}
    )
    if answer is None:
        raise RuntimeError(tr("No controller could sign the certificate."))
    return str(answer["cert"]).encode()


def _web_port(rt: Runtime) -> tuple[str, int]:
    """Where this node reaches its own web port."""
    host, _, port = rt.config.listen.web.rpartition(":")
    host = host.strip("[]")
    return {"0.0.0.0": "127.0.0.1", "::": "::1", "": "127.0.0.1"}.get(host, host), int(port)  # noqa: S104


async def _listening(rt: Runtime) -> bool:
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(*_web_port(rt)), 5)
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


def _write(path: Path, data: bytes) -> None:
    certificates._write(path, data)


async def _answers(rt: Runtime, ca: bytes, cert: bytes) -> bool:
    """Whether the web port now presents exactly `cert`, accepted by the authority."""
    host, port = _web_port(rt)
    context = ssl.create_default_context(cadata=ca.decode())
    context.check_hostname = False
    _, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=context, server_hostname=host), 10
    )
    try:
        found = writer.get_extra_info("ssl_object").getpeercert(True)
    finally:
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()
    der = x509.load_pem_x509_certificate(cert).public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(found).digest() == hashlib.sha256(der).digest()


def _restore(rt: Runtime, earlier: list[tuple[Path, bytes | None]]) -> None:
    for file, content in earlier:
        if content is None:
            file.unlink(missing_ok=True)
        else:
            _write(file, content)
    rt.reload_web()


def revert(rt: Runtime) -> None:
    """Serve what this node served before its last switch."""
    if rt.web_before:
        _restore(rt, rt.web_before)
        rt.web_before = []


async def adopt(rt: Runtime) -> None:
    """Serve a new certificate of the authority on this node, or keep what it serves."""
    own = rt.web_certificate_file
    if own is None or rt.identity is None:
        raise RuntimeError(tr("This node does not serve its own certificate."))
    first = own.read_bytes()
    taken = webtls.served(Path(rt.config.data_dir), own) is not None
    if not taken and not webtls.made_here(first):
        raise RuntimeError(tr("It uses a certificate of its own, which OpsTend does not replace."))
    doc = current(rt.store)
    if doc is None:
        raise RuntimeError(tr("There is no authority yet."))
    ca = doc["ca"].encode()
    key = ec.generate_private_key(ec.SECP256R1())
    cert = await _new_certificate(
        rt,
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ),
    )
    address = rt.config.node.address
    if not webtls.issued_by(cert, ca) or (
        webtls.covers(first, address) and not webtls.covers(cert, address)
    ):
        raise RuntimeError(tr("The new certificate would not do for this computer's address."))
    folder = Path(rt.config.data_dir) / "web"
    folder.mkdir(mode=0o700, exist_ok=True)
    files = [
        folder / "tls.crt",
        folder / "tls.key",
        folder / "ca.crt",  # for `opstend web-certificate`, to show its fingerprint
        Path(rt.config.data_dir) / webtls.ADOPTED,
        Path(rt.config.data_dir) / webtls.OWN,  # removed below, put back with the rest
    ]
    before = [f.read_bytes() if f.exists() else None for f in files]
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    record = json.dumps({"replaces": webtls.fingerprint(first)}).encode()
    for file, data in zip(files[:-1], (cert, key_pem, ca, record), strict=True):
        _write(file, data)
    try:
        rt.reload_web()
        if not await _answers(rt, ca, cert):
            raise RuntimeError(tr("The web app did not answer with the new certificate."))
    except Exception:
        _restore(rt, list(zip(files, before, strict=True)))
        raise
    rt.web_before = list(zip(files, before, strict=True))
    (Path(rt.config.data_dir) / webtls.OWN).unlink(missing_ok=True)
    rt.audit.record("cluster", "node.web_certificate", f"node/{rt.config.node.id}")
    log.info("this node serves a certificate of OpsTend's web authority")


async def _adopt_here(rt: Runtime, fingerprint: str) -> None:
    """`adopt`, once this node's copy of the data has the authority named."""
    for _ in range(_WAIT * 10):
        doc = current(rt.store)
        if doc and webtls.fingerprint(doc["ca"].encode()) == fingerprint:
            return await adopt(rt)
        await asyncio.sleep(0.1)
    raise RuntimeError(tr("The authority has not reached this computer yet."))


async def _adopt_on(rt: Runtime, node_id: str, ca: bytes) -> None:
    fingerprint = webtls.fingerprint(ca)
    if node_id == rt.config.node.id:
        return await _adopt_here(rt, fingerprint)
    peers = json.loads(rt.store.meta("peers") or "{}")
    if node_id not in peers or rt.identity is None:
        raise RuntimeError(tr("It has no address in the cluster."))
    async with httpx.AsyncClient(verify=rt.identity.client_context(), timeout=90) as client:
        response = await client.post(
            f"{peers[node_id]}/cluster/web-certificate/adopt", json={"authority": fingerprint}
        )
    if response.status_code != 200:
        raise RuntimeError(str(response.json().get("detail", response.status_code))[:300])


async def _revert_on(rt: Runtime, node_id: str) -> None:
    if node_id == rt.config.node.id:
        return revert(rt)
    peers = json.loads(rt.store.meta("peers") or "{}")
    assert rt.identity is not None  # noqa: S101 - it took the certificate a moment ago
    async with httpx.AsyncClient(verify=rt.identity.client_context(), timeout=60) as client:
        response = await client.post(f"{peers[node_id]}/cluster/web-certificate/revert")
    response.raise_for_status()


# --- in the background ------------------------------------------------------------


async def fetch_key(rt: Runtime) -> bool:
    """A voter without the authority's key gets it from a voter that has it."""
    doc = current(rt.store)
    if doc is None or rt.identity is None or rt.config.node.id not in rt.raft.voters:
        return False
    ca = doc["ca"].encode()
    if _key_for(rt, ca) is not None:
        return False
    sealing, kem_key = offer()
    answer = await certificates._ask(rt, "/cluster/web-certificate/key", {"sealing": sealing})
    if answer is None:
        return False
    pem = open_sealed(certificates.private_key(rt.identity), answer["sealed"], kem_key)
    store_key(rt, pem)
    return _key_for(rt, ca) is not None


def due(rt: Runtime, within_days: int | None = None) -> bool:
    """Whether this node should take a new certificate by itself."""
    doc, own = current(rt.store), rt.web_certificate_file
    if doc is None or own is None or rt.identity is None:
        return False
    node_id = rt.config.node.id
    cert = webtls.served(Path(rt.config.data_dir), own)
    if (Path(rt.config.data_dir) / webtls.OWN).exists():
        return False  # a person took it back to its own certificate
    if rt.config.node.address not in doc["nodes"].get(node_id, []):
        return False  # a person approves a new address first
    if cert is None:
        # A node takes one by itself when it joined after the authority was made, or had
        # one before and its file was renewed since (by a move, or `--renew`).
        before = (Path(rt.config.data_dir) / webtls.ADOPTED).exists()
        return (before or node_id in doc.get("join", [])) and webtls.made_here(own.read_bytes())
    try:
        pem = cert.read_bytes()
        leaf = x509.load_pem_x509_certificate(pem)
    except (OSError, ValueError):
        return True
    # Another authority than its own changes what every client and published name
    # checks: only a job does that.
    if not webtls.issued_by(pem, doc["ca"].encode()):
        return False
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(cert, cert.with_name("tls.key"))
    except (OSError, ssl.SSLError):
        return True  # the pair does not fit: the node serves its own file meanwhile
    now = datetime.now(UTC)
    until = leaf.not_valid_after_utc
    # Never more than half its life ahead, or a fresh one would be due at once.
    ahead = min(
        timedelta(days=certificates.window(node_id, within_days)),
        (until - leaf.not_valid_before_utc) / 2,
    )
    if until - now >= ahead:
        return False
    # The authority's own end cuts certificates short: a new one has to last longer.
    end = x509.load_pem_x509_certificate(doc["ca"].encode()).not_valid_after_utc
    return min(now + timedelta(days=webtls.LEAF_DAYS), end) - until > _WORTH


async def renew_if_due(rt: Runtime, within_days: int | None = None) -> bool:
    await fetch_key(rt)
    if rt.raft.role == Role.LEADER:
        await enroll_new(rt)
    # Just after a start the web app may not be there yet to be checked.
    if time.monotonic() < rt.web_retry_at or not due(rt, within_days) or not await _listening(rt):
        return False
    try:
        await adopt(rt)
    except Exception:
        rt.web_retry_at = time.monotonic() + _RETRY
        raise
    return True


# --- what a person has to know -----------------------------------------------------


def _ends(doc: dict[str, Any]) -> datetime:
    return x509.load_pem_x509_certificate(doc["ca"].encode()).not_valid_after_utc


def expiring(doc: dict[str, Any]) -> bool:
    return _ends(doc) - datetime.now(UTC) < EXPIRY_WARNING


def unconfirmed(rt: Runtime) -> list[str]:
    """Nodes that moved: their address is not among the names a person approved, so
    they get no further certificate until somebody confirms it.
    """
    doc = current(rt.store)
    if doc is None:
        return []
    found = []
    for node_id, names in doc["nodes"].items():
        node = rt.store.get("node", node_id)
        web = (node or {}).get("web") or {}
        if node is None or node.get("state") == NodeState.LEFT:
            continue
        if (web.get("replaceable") or web.get("authority")) and node.get("address") not in names:
            found.append(node_id)
    return sorted(found)


def behind(rt: Runtime) -> list[str]:
    """Nodes that still serve a certificate of an earlier authority."""
    return sorted(
        n["id"]
        for n in rt.store.list("node")
        if n.get("state") != NodeState.LEFT and (n.get("web") or {}).get("outdated")
    )


def _just_switched(rt: Runtime) -> bool:
    """Whether a job of the authority runs or ended a moment ago: what the nodes say
    about themselves is then from before."""
    recent = datetime.now(UTC) - timedelta(minutes=2)
    return any(
        j.target == TARGET and (j.state not in jobs.TERMINAL or j.updated_at > recent)
        for j in rt.engine.list()
    )


def wanted(rt: Runtime) -> list[dict[str, Any]]:
    """A finding and its job when the authority ends soon, a node moved or one still
    serves a certificate of an earlier authority, in the form of
    `selfmanage.system_services`."""
    doc = current(rt.store)
    if doc is None or rt.demo:
        return []
    moved, ends = unconfirmed(rt), expiring(doc)
    earlier = [] if _just_switched(rt) else behind(rt)
    if not moved and not ends and not earlier:
        return []
    if ends:
        date = _ends(doc).date().isoformat()
        key = f"web-authority:ends:{webtls.fingerprint(doc['ca'].encode())}"
        title = tr("Replace the certificate authority of the web app before {date}", date=date)
        why = tr(
            "It ends on {date}, and from then on browsers refuse the certificates of your "
            "computers. Every device has to trust the new one once",
            date=date,
        )
    elif moved:
        where = ",".join(f"{n}={rt.store.get('node', n)['address']}" for n in moved)  # type: ignore[index]
        key = f"web-authority:address:{where}"
        title = tr("Confirm the new address of {nodes}", nodes=_listed(rt, moved))
        why = tr(
            "The certificate of the web app of {nodes} does not name the new address, and it "
            "is not renewed until a person confirms it",
            nodes=_listed(rt, moved),
        )
    else:
        key = f"web-authority:behind:{webtls.fingerprint(doc['ca'].encode())}:{','.join(earlier)}"
        title = tr(
            "Switch {nodes} to the present certificate authority", nodes=_listed(rt, earlier)
        )
        why = tr(
            "The web app of {nodes} still has a certificate of the earlier authority, which "
            "OpsTend does not exchange by itself",
            nodes=_listed(rt, earlier),
        )
    item: dict[str, Any] = {
        "target": TARGET,
        "key": key,
        "title": title,
        "reason": why,
        "ask": True,
        "steps": [],
    }
    if any(j.get("idempotency_key") == key for j in rt.store.where("job", "state", "rejected")):
        item["rule"] = tr("You declined this. It can be done under Settings, API access")
    else:
        item["steps"] = [step(rt, doc["scope"], doc.get("extra", []), ends)]
    return [item]


def routes(app: FastAPI, rt: Runtime, caller: Any) -> None:
    """The cluster port's part: nodes among themselves."""

    @app.post("/cluster/web-certificate/sign")
    async def sign(body: dict[str, Any], request: Request) -> dict[str, str]:
        peer: Peer = caller(request)
        try:
            cert = sign_for(rt, peer.node_id, str(body.get("public", "")).encode())
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(403, str(exc)) from exc
        rt.audit.record("cluster", "node.web_certificate", f"node/{peer.node_id}")
        return {"cert": cert.decode()}

    @app.post("/cluster/web-certificate/key")
    async def key(body: dict[str, Any], request: Request) -> dict[str, Any]:
        peer: Peer = caller(request)
        if peer.node_id not in rt.raft.voters:
            raise HTTPException(403, "only voters hold the authority's key")
        doc = current(rt.store)
        pem = _key_for(rt, doc["ca"].encode()) if doc else None
        if pem is None:
            raise HTTPException(409, "this node does not hold it")
        rt.audit.record("cluster", "node.web_ca_key", f"node/{peer.node_id}")
        return {"sealed": seal_for(peer.public_key_pem, pem, body.get("sealing"))}

    @app.post("/cluster/web-certificate/revert")
    async def back(request: Request) -> dict[str, bool]:
        peer: Peer = caller(request)
        if peer.node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node asks for this")
        revert(rt)
        return {"ok": True}

    @app.post("/cluster/web-certificate/adopt")
    async def take(body: dict[str, Any], request: Request) -> dict[str, bool]:
        peer: Peer = caller(request)
        if peer.node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node asks for this")
        try:
            await _adopt_here(rt, str(body.get("authority", "")))
        except Exception as exc:
            log.warning("kept the web certificate: %s", exc)
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}


# --- for the web app ------------------------------------------------------------


def job(rt: Runtime, scope: str, extra: list[str], replace: bool, user: str) -> jobs.Job:
    carried = {
        str(n).lower()
        for node in rt.store.list("node")
        for n in (node.get("web") or {}).get("names") or []
    }
    for name in extra:
        if not (name.isascii() and name.isalpha() and name.lower() in carried):
            raise HTTPException(
                422,
                tr(
                    "{name} is not a short name of letters that one of your computers has.",
                    name=name,
                ),
            )
    title = tr("One certificate authority for the web app on all computers")
    if replace:
        title = tr("Replace the certificate authority of the web app")
    return jobs.Job(
        title=title,
        category="system",
        target=TARGET,
        requested_by=user,
        steps=[step(rt, scope, extra, replace)],
    )


def overview(rt: Runtime, scope: str) -> dict[str, Any]:
    """The authority, if there is one, and what turning it on (again) would do."""
    doc = current(rt.store)
    found = None
    if doc:
        pem = doc["ca"].encode()
        until = x509.load_pem_x509_certificate(pem).not_valid_after_utc
        found = {
            "pem": doc["ca"],
            "fingerprint": webtls.fingerprint(pem),
            "until": until.date().isoformat(),
            "permitted": doc["permitted"],
            "scope": doc["scope"],
        }
    would = plan(rt, scope)
    using = [
        _name(rt, n["id"]) for n in rt.store.list("node") if (n.get("web") or {}).get("authority")
    ]
    return {
        "authority": found,
        "using": sorted(using),
        "nodes": sorted(_name(rt, n) for n in would["nodes"]),
        "permitted": would["permitted"],
        "uncovered": would["uncovered"],
        "expiring": doc is not None and expiring(doc),
        "confirm": [_name(rt, n) for n in unconfirmed(rt)],
        "behind": [_name(rt, n) for n in behind(rt)],
        "left": [{"node": _name(rt, n["node"]), "why": n["why"]} for n in would["left"]],
    }


def shown_certificate(rt: Runtime, served: bytes) -> bytes:
    """What a browser or program is to trust for the certificate served: the
    authority's, if it signed it, else that certificate itself.
    """
    doc = current(rt.store)
    if doc and webtls.issued_by(served, doc["ca"].encode()):
        return str(doc["ca"]).encode()
    return served
