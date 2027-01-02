"""This node's cluster identity and the cluster endpoints.

* The first node creates the cluster CA and issues itself a certificate.
* Another node joins with a token: it checks the CA fingerprint in the token and the
  CA's signature over the issuing node's web certificate, sends a certificate request
  with an HMAC proof to that web port, and receives its certificate, the CA and the
  peer list.
* Nodes talk Raft, forward writes to the leader and send heartbeats over the
  cluster port with mutual TLS. Only certificates from the cluster CA are
  accepted, and the certificate's node id must match the claimed sender.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import ssl
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from opstend import i18n, tlsgroups
from opstend.cluster import (
    addresses,
    certificates,
    datakey,
    guest_probe,
    moved,
    reach_probe,
    reports,
    views,
    webauthority,
)
from opstend.cluster.consensus import NotLeader, Role, SnapshotRequest, ViewRequest, VoteRequest
from opstend.cluster.enrollment import (
    ClusterCA,
    EnrollmentError,
    check_answer,
    check_web_certificate,
    key_pem,
    make_csr,
    new_key,
)
from opstend.cluster.peers import (
    REMOVED,
    RESTRICTED_MAY,
    Connections,
    Peer,
    is_revoked,
    peer_context,
    restricted,
)
from opstend.cluster.transport import decode, decode_append, encode
from opstend.core import inflight
from opstend.core.models import Node, Trust, Usage
from opstend.core.store import StaleKey
from opstend.disaster import audit_archive, auditlogs
from opstend.disaster import copies as state_copies
from opstend.disaster import guard as restore_guard
from opstend.disaster.copies import NAME
from opstend.i18n import tr
from opstend.logtext import one_line as _one_line
from opstend.proxmox import firewall_reach
from opstend.secrets import KEY_ID, DataKey, offer, open_sealed, seal_for
from opstend.security import release
from opstend.updates import selfupdate
from opstend.workloads import backups, bootgate, copying, transfer

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.cluster")


class Identity:
    """Files under <data_dir>/cluster: ca.crt, (ca.key on voters), node.crt, node.key."""

    def __init__(self, data_dir: Path, post_quantum: bool = True) -> None:
        self.dir = data_dir / "cluster"
        # Between nodes only the post-quantum hybrid key exchange (see tlsgroups).
        self.post_quantum = post_quantum
        # Whether a certificate was taken back (set by whoever knows the removals).
        self.revoked: Callable[[Peer], bool] = lambda _: False

    @property
    def exists(self) -> bool:
        return (self.dir / "node.crt").exists()

    def path(self, name: str) -> Path:
        return self.dir / name

    def membership(self) -> dict[str, Any]:
        """Voters and peers this node started with (from bootstrap or join).

        Raft rebuilds membership from its log, but a node that has just joined has an
        empty log. Without this record it would believe it is the only voter after a
        restart, elect itself and overwrite the real cluster.
        """
        try:
            data: dict[str, Any] = json.loads(self.path("membership.json").read_text())
        except (OSError, ValueError):
            return {}
        return data

    def _save_membership(
        self, voters: list[str], peers: dict[str, str], founder: bool, view_only: bool = False
    ) -> None:
        body = {"voters": voters, "peers": peers, "founder": founder, "view_only": view_only}
        self._write("membership.json", json.dumps(body).encode(), secret=True)

    def bootstrap(self, cluster_name: str, node_id: str, addresses: list[str]) -> ClusterCA:
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._save_membership([node_id], {}, founder=True)
        ca = ClusterCA.create(cluster_name)
        key = new_key()
        cert = ca.sign(make_csr(key, node_id, addresses))
        self._write("ca.crt", ca.cert_pem)
        self._write("ca.key", ca.key_pem(), secret=True)
        self._write("node.key", key_pem(key), secret=True)
        self._write("node.crt", cert)
        return ca

    def ca(self) -> ClusterCA | None:
        if not self.path("ca.key").exists():
            return None
        return ClusterCA(self.path("ca.crt").read_bytes(), self.path("ca.key").read_bytes())

    def _write(self, name: str, data: bytes, secret: bool = False) -> None:
        p = self.path(name)
        p.write_bytes(data)
        p.chmod(0o600 if secret else 0o644)

    def server_context(self) -> ssl.SSLContext:
        """The cluster port: TLS 1.3, a certificate of the cluster CA, hybrid key exchange."""
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH, cafile=str(self.path("ca.crt")))
        ctx.load_cert_chain(str(self.path("node.crt")), str(self.path("node.key")))
        ctx.verify_mode = ssl.CERT_REQUIRED
        return tlsgroups.cluster(ctx, self.post_quantum)

    def client_context(self, node_id: str) -> ssl.SSLContext:
        """For connections to the node `node_id`, and to nobody else."""
        ctx = peer_context(node_id, str(self.path("ca.crt")), lambda peer: self.revoked(peer))
        ctx.load_cert_chain(str(self.path("node.crt")), str(self.path("node.key")))
        return tlsgroups.cluster(ctx, self.post_quantum)

    async def join(self, token: str, node_id: str, info: dict[str, Any]) -> dict[str, Any]:
        """Join the cluster that issued `token`. Returns peers and voters."""
        fp, secret = ClusterCA.parse_token(token)
        server = ClusterCA.token_address(token)
        if not server:
            raise EnrollmentError("the token carries no address; create a new token in the web app")
        # The web port has a certificate of its own, so nothing in the token names it. It
        # is read once, then every request is pinned to it, and nothing is sent until the
        # cluster CA (pinned by the fingerprint in the token) has vouched for it.
        seen = await _web_certificate_of(server)
        key = new_key()
        csr = make_csr(key, node_id, info.get("addresses", []))
        # Which formats of sealed data this node opens, with a fresh ML-KEM key for the
        # hybrid one. It is part of what the node says about itself, so the proof covers
        # it: nobody between the two machines can strip it to force the older format.
        sealing, kem_key = offer()
        info = {**info, "sealing": sealing}
        async with httpx.AsyncClient(verify=pinned_context(seen), timeout=15) as client:
            answer = await client.get(f"https://{server}/api/cluster/web-proof")
            if answer.status_code != 200:
                raise EnrollmentError(
                    f"{server} cannot vouch for its web certificate ({_detail(answer)}); if the "
                    "cluster runs an older OpsTend, update it first"
                )
            proof = answer.json()
            ca_pem = str(proof.get("ca", "")).encode()
            try:
                ca_fp = _fingerprint(ca_pem)
            except ValueError as exc:
                raise EnrollmentError("the cluster sent no CA certificate") from exc
            if not ca_fp.startswith(fp):
                raise EnrollmentError("the cluster CA does not match the token")
            check_web_certificate(ca_pem, seen, str(proof.get("signature", "")))
            # The proof binds the code to this request and to what we say about ourselves;
            # the answer is accepted only with a signature of the pinned CA, for this request.
            resp = await client.post(
                f"https://{server}/api/cluster/join",
                json={
                    "csr": csr.decode(),
                    "proof": ClusterCA.proof(secret, csr, info),
                    "token_hash": hashlib.sha256(secret).hexdigest(),
                    "node": info,
                },
                # Reasons for a refusal come back in the language of the person joining.
                headers={"accept-language": i18n.current.get()},
            )
        if resp.status_code != 200:
            raise EnrollmentError(resp.json().get("detail", "join refused"))
        data: dict[str, Any] = resp.json()
        check_answer(ca_pem, csr, data)
        check_issued(ca_pem, data["cert"].encode(), key, node_id)
        self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._save_membership(
            list(data["voters"]),
            dict(data["peers"]),
            founder=False,
            view_only=bool(data.get("view_only")),
        )
        self._write("ca.crt", ca_pem)
        self._write("node.key", key_pem(key), secret=True)
        if data.get("data_key"):
            DataKey(open_sealed(key, data["data_key"], kem_key)).save(self.path("data.key"))
        # node.crt marks a complete identity, so it is written last.
        self._write("node.crt", data["cert"].encode())
        return data


async def _web_certificate_of(server: str) -> bytes:
    """The certificate the web port at `server` presents, as PEM. Only read here; it is
    trusted once the cluster CA vouches for it.
    """
    host, _, port = server.rpartition(":")
    if not host or not port.isdigit():
        raise EnrollmentError(f"the token's address {server} names no port")
    try:
        pem = await asyncio.to_thread(
            ssl.get_server_certificate, (host.strip("[]"), int(port)), timeout=15
        )
    except (OSError, ssl.SSLError) as exc:
        raise EnrollmentError(f"{server} cannot be reached ({type(exc).__name__})") from exc
    return pem.encode()


def pinned_context(cert_pem: bytes) -> ssl.SSLContext:
    """Accepts exactly this certificate, whatever names it carries."""
    ctx = ssl.create_default_context(cadata=cert_pem.decode())
    ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN  # the leaf itself is the anchor
    ctx.check_hostname = False  # pinned: the names of a pinned certificate add nothing
    return ctx


def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.status_code))[:200]
    except ValueError:
        return str(resp.status_code)


def check_issued(ca_pem: bytes, cert_pem: bytes, key: Any, node_id: str) -> None:
    from cryptography import x509

    from opstend.cluster.enrollment import public_fingerprint

    ca = x509.load_pem_x509_certificate(ca_pem)
    cert = x509.load_pem_x509_certificate(cert_pem)
    try:
        cert.verify_directly_issued_by(ca)
    except Exception as exc:
        raise EnrollmentError("the returned certificate is not from the pinned cluster CA") from exc
    if public_fingerprint(cert.public_key()) != public_fingerprint(key):  # type: ignore[arg-type]
        raise EnrollmentError("the returned certificate is not for this node's key")
    cn = cert.subject.rfc4514_string()
    if f"CN={node_id}" not in cn:
        raise EnrollmentError("the returned certificate names another node")


def _fingerprint(pem: bytes) -> str:
    from opstend.cluster.enrollment import fingerprint

    return fingerprint(pem)


class PeerGate:
    """Refuses requests, including WebSockets, from certificates that may not ask."""

    def __init__(self, app: Any, refusal: Any) -> None:
        self.app, self.refusal = app, refusal

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] in ("http", "websocket"):
            if reason := self.refusal(scope):
                path = _one_line(scope.get("path"))
                log.warning("refused a cluster request to %s: %s", path, reason)
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await JSONResponse({"detail": reason}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)


class JoinRequest(BaseModel):
    csr: str
    proof: str
    token_hash: str
    node: dict[str, Any]


def _machine_of(rt: Runtime, node: dict[str, Any]) -> str | None:
    """The one machine a node at another site may report: the one it already is, or at
    first the one named like it, if nothing else is that machine.
    """
    if node.get("host_id"):
        return str(node["host_id"])
    wanted = f"linux:{node['name']}"
    taken = any(
        other["id"] != node["id"] and other.get("host_id") == wanted
        for other in rt.store.list("node")
    )
    configured = wanted in rt.integrations.linux and wanted not in rt.integrations.local
    known = rt.store.get("host", wanted) is not None
    return None if taken or configured or known else wanted


def web_routes(app: FastAPI, rt: Runtime) -> None:
    """Join endpoints on the web port (TLS, no session: the token proves the right)."""

    @app.get("/api/cluster/ca")
    async def cluster_ca() -> Any:
        """The cluster's CA certificate. Joining nodes check it against the connection code."""
        from fastapi.responses import Response

        path = rt.identity.path("ca.crt") if rt.identity else None
        if path is None or not path.exists():
            raise HTTPException(404, "no cluster yet")
        return Response(path.read_bytes(), media_type="application/x-pem-file")

    @app.get("/api/cluster/web-proof")
    async def cluster_web_proof() -> dict[str, str]:
        """The cluster's CA certificate and its signature over this node's web certificate.
        A joining node checks the CA against its connection code and the signature against
        the certificate it is connected to, before it sends its request.
        """
        ca = rt.identity.ca() if rt.identity else None
        if ca is None:
            raise HTTPException(409, "this node cannot sign; send the request to a voter")
        found = rt.web_certificate
        try:
            pem = found.read_bytes() if found is not None else b""
        except OSError:
            pem = b""
        if not pem:
            raise HTTPException(404, tr("This node does not serve its own certificate."))
        return {"ca": ca.cert_pem.decode(), "signature": ca.sign_web_certificate(pem)}

    @app.post("/api/cluster/join")
    async def cluster_join(body: JoinRequest) -> dict[str, Any]:
        """Used by a joining node: redeem a one-time connection code for a node certificate. No
        session; the code is the proof.
        """
        ca = rt.identity.ca() if rt.identity else None
        if ca is None:
            raise HTTPException(409, "this node cannot sign; send the request to a voter")
        token = rt.store.get("join_token", body.token_hash)
        if token is None or datetime.fromisoformat(token["expires"]) < datetime.now(UTC):
            raise HTTPException(403, tr("The connection code is unknown, already used or expired."))
        if token.get("job") and not _under_way(rt.store.get("job", str(token["job"]))):
            # The machine of a job that ended: nobody would look after it here (#1240).
            raise HTTPException(403, tr("The connection code is unknown, already used or expired."))
        ca.remember_token(body.token_hash, datetime.fromisoformat(token["expires"]))
        try:
            cert = (
                ca.redeem(body.csr.encode(), body.proof, body.token_hash)
                if _proof_ok(body, token)
                else None
            )
        except EnrollmentError as exc:
            raise HTTPException(403, str(exc)) from exc
        if cert is None:
            raise HTTPException(403, "token proof does not match the request")
        node_id = ca.verify_node_cert(cert)
        existing = rt.store.get("node", node_id)
        if existing and existing.get("state") in ("healthy", "joining", "suspect"):
            # Joining under a taken name would replace that node without a word.
            raise HTTPException(
                409,
                tr(
                    "A machine named {name} is still listed in the cluster. "
                    "Remove it first (Cluster and roles), or join under another name.",
                    name=existing.get("name", node_id),
                ),
            )
        info = body.node
        name = str(info.get("name", node_id))[:64]
        if any(
            other["id"] != node_id and str(other.get("name", "")).lower() == name.lower()
            for other in rt.store.list("node")
        ):
            raise HTTPException(
                409,
                tr(
                    "A machine named {name} is still listed in the cluster. "
                    "Remove it first (Cluster and roles), or join under another name.",
                    name=name,
                ),
            )
        labels = {str(k)[:64]: str(v)[:64] for k, v in dict(info.get("labels", {})).items()}
        if token.get("external"):
            # Decided by whoever created the code, not by the machine that uses it.
            trust = Trust.MEMBER if token.get("trust") == Trust.MEMBER else Trust.MANAGED
            labels.update(external="yes", trust=str(trust))
            if trust == Trust.MANAGED:
                labels["voter"] = "no"
            else:
                labels.pop("voter", None)
        elif token.get("trust") == Trust.MANAGED:
            # A machine of this site that only carries out: the Proxmox server whose
            # controller moved into a container of its own.
            labels.update(trust=str(Trust.MANAGED), voter="no")
        try:
            joining = Node.model_validate(
                {
                    "id": node_id,
                    "name": name,
                    "address": str(info.get("address", ""))[:255],
                    "version": str(info.get("version", ""))[:64],
                    "state": "joining",
                    "voter": False,
                    "site": str(info.get("site", "default"))[:64],
                    "labels": labels,
                    "capacity": info.get("capacity") or {},
                    "features": features_of(list(info.get("features") or [])),
                }
            ).model_dump(mode="json")
        except ValidationError as exc:
            raise HTTPException(422, "the description of the new node cannot be read") from exc
        await rt.write({"op": "delete", "kind": "join_token", "id": body.token_hash})
        await rt.write({"op": "put", "kind": "node", "id": node_id, "data": joining})
        # Joined anew (#923): where a node of this id was followed to says nothing.
        for key, value in addresses.forgotten(rt.store, node_id).items():
            await rt.write({"op": "meta", "key": key, "value": value})
        peers = json.loads(rt.store.meta("peers") or "{}")
        peers[node_id] = f"https://{info.get('address')}:{info.get('cluster_port', 47471)}"
        await rt.write({"op": "meta", "key": "peers", "value": json.dumps(peers)})
        # A restore from a copy older than this must not make a second machine this node.
        arrived = restore_guard.arrival(rt.store, node_id, "joined", joining["address"])
        await rt.write({"op": "meta", "key": restore_guard.ARRIVALS, "value": arrived})
        rt.audit.record("cluster", "node.join", f"node/{node_id}")
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        node_key = (
            x509.load_pem_x509_certificate(cert)
            .public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
        )
        answer = {
            "cert": cert.decode(),
            "peers": peers,
            "voters": list(rt.raft.voters),
            "weak": rt.raft.weak,
            "node_id": node_id,
        }
        if views.lives_from_views(joining, list(rt.raft.voters)):
            answer["view_only"] = True
        else:
            # Hybrid when the new node offers it (see opstend.secrets); a node of an
            # earlier version offers nothing and gets the format it knows.
            answer["data_key"] = seal_for(node_key, rt.vault.key.key, info.get("sealing"))
        return {**answer, "signature": ca.sign_answer(body.csr.encode(), answer)}


STALE_KEY = "stale data key"
# The longest a command the leader runs on this node's machine may take.
EXEC_LIMIT = 6 * 3600.0


# What a node says it can do. Bounded, but with room: a feature cut off here silently
# turns it off for that node (see tests/test_node_features.py). Leaders of earlier versions
# (up to 1.121) keep the first 64.
MAX_FEATURES = 128


def features_of(found: Any) -> list[str]:
    """The features a node reports, as names of at most 32 characters."""
    if not isinstance(found, list):
        return []
    return [str(f)[:32] for f in found[:MAX_FEATURES]]


def _python_of(found: Any) -> dict[str, Any] | None:
    """What a node says it runs on, cut to what is expected; an older version says nothing."""
    if not isinstance(found, dict) or not re.fullmatch(
        r"\d{1,2}\.\d{1,3}\.\d{1,3}", str(found.get("version", ""))
    ):
        return None
    return {"version": str(found["version"]), "own": found.get("own") is True}


def _restart_waits(found: Any) -> list[str] | None:
    """What a node says its announced restart waits for, cut to what is expected. None: no
    restart is announced there, or an earlier version, which does not say."""
    if not isinstance(found, list):
        return None
    return [_one_line(w)[:200] for w in found[:20]]


def _address_note(found: Any) -> dict[str, str]:
    """What a node says about its configuration file, cut to what is expected."""
    if not isinstance(found, dict):
        return {}
    return {k: _one_line(found[k])[:45] for k in ("by_hand", "failed", "boot_rules") if k in found}


def _update_result(found: Any) -> dict[str, Any] | None:
    """What a node says about its last update, cut to what is expected."""
    if not isinstance(found, dict):
        return None
    jobs = found.get("jobs")
    lost = found.get("lost")
    pairs = [
        [_one_line(p[0])[:200], str(p[1])[:40]]
        for p in (lost if isinstance(lost, list) else [])[:50]
        if isinstance(p, list) and len(p) == 2
    ]
    return {
        "version": str(found.get("version", ""))[:32],
        "ok": found.get("ok") is True,
        "message": _one_line(found.get("message", ""))[:500],
        "at": str(found.get("at", ""))[:40],
        # Which jobs kept it from restarting (see `selfupdate.JobsStillRun`).
        **(
            {"jobs": [_one_line(j)[:200] for j in jobs[:20]]}
            if isinstance(jobs, list) and jobs
            else {}
        ),
        # What it no longer keeps after going back (see `workloads.going_back`).
        **({"lost": pairs} if pairs else {}),
    }


def _under_way(job: dict[str, Any] | None) -> bool:
    return job is not None and job.get("state") in ("running", "verifying")


def _proof_ok(body: JoinRequest, token: dict[str, Any]) -> bool:
    import hmac

    secret = bytes.fromhex(token["secret"])
    expected = ClusterCA.proof(secret, body.csr.encode(), body.node)
    return hmac.compare_digest(expected, body.proof)


def cluster_app(rt: Runtime, connections: Connections) -> FastAPI:
    """Endpoints on the cluster port. The TLS layer already required a CA certificate;
    here the certificate also has to belong to a node that may ask (see peers).
    """
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def refusal(scope: Any) -> str:
        peer = connections.of(scope)
        if peer is None:
            return "no client certificate"
        if is_revoked(rt.store, peer):
            return REMOVED
        path = scope.get("path", "")
        if restricted(rt.store, rt.raft.voters, peer.node_id) and path not in RESTRICTED_MAY:
            return "a node at another site without a vote cannot command this one"
        return ""

    app.add_middleware(PeerGate, refusal=refusal)

    def caller(request: Request) -> Peer:
        peer = connections.of(request.scope)
        if peer is None:  # the gate refused already
            raise HTTPException(403, "no client certificate")
        return peer

    @app.post("/cluster/certificate/renew")
    async def renew_certificate(body: dict[str, Any], request: Request) -> dict[str, str]:
        """A member renews its certificate; only its own, for the key it already uses."""
        ca = rt.identity.ca() if rt.identity else None
        if ca is None:
            raise HTTPException(409, "this node cannot sign")
        peer = caller(request)
        try:
            cert = certificates.sign_renewal(ca, str(body.get("csr", "")).encode(), peer)
        except (EnrollmentError, ValueError) as exc:
            raise HTTPException(403, str(exc)) from exc
        rt.audit.record("cluster", "node.certificate", f"node/{peer.node_id}")
        return {"cert": cert.decode()}

    @app.post("/cluster/certificate/ca-key")
    async def ca_key(request: Request) -> dict[str, Any]:
        """A voter asks for the CA key; it is encrypted so that only that node can read it.
        A voter of an earlier version sends no body and gets the older format.
        """
        peer = caller(request)
        if peer.node_id not in rt.raft.voters or rt.identity is None:
            raise HTTPException(403, "only voters hold the CA key")
        try:
            asked = await request.json()
        except ValueError:
            asked = {}
        offered = asked.get("sealing") if isinstance(asked, dict) else None
        sealed = certificates.share_ca_key(rt.identity, peer, offered)
        if sealed is None:
            raise HTTPException(409, "this node does not hold it")
        rt.audit.record("cluster", "node.ca_key", f"node/{peer.node_id}")
        return {"sealed": sealed}

    webauthority.routes(app, rt, caller)

    def speaks_for_itself(request: Request, named: str) -> None:
        if caller(request).node_id != named:
            raise HTTPException(403, "a node speaks only for itself")

    @app.post(moved.PATH)
    async def moved_node(body: dict[str, Any], request: Request) -> dict[str, str]:
        """A node is reached at another address than the fleet has (see `moved`)."""
        source = request.client.host if request.client else ""
        try:
            return await moved.receive(rt, caller(request).node_id, source, body)
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc

    @app.post("/cluster/raft/pre-vote")
    async def pre_vote(body: dict[str, Any], request: Request) -> dict[str, Any]:
        asked = decode(VoteRequest, body)
        speaks_for_itself(request, asked.candidate)
        return encode(await rt.raft.handle_pre_vote(asked))

    @app.post("/cluster/raft/vote")
    async def vote(body: dict[str, Any], request: Request) -> dict[str, Any]:
        asked = decode(VoteRequest, body)
        speaks_for_itself(request, asked.candidate)
        return encode(await rt.raft.handle_vote(asked))

    async def arriving(request: Request) -> dict[str, Any]:
        """The body of a message that may be large. While it arrives over a slow link,
        the consensus hears that its sender is there (see `RaftNode.receiving`).
        """
        sender = caller(request).node_id
        parts = []
        try:
            async for part in request.stream():
                parts.append(part)
                rt.raft.receiving(sender)
        except ClientDisconnect as exc:
            # The sender gave up, for example because a newer leader took over. Nothing
            # is wrong here, and nobody waits for an answer.
            raise HTTPException(400, "the sender went away") from exc
        try:
            body = json.loads(b"".join(parts))
        except ValueError as exc:
            raise HTTPException(400, "not a message") from exc
        if not isinstance(body, dict):
            raise HTTPException(400, "not a message")
        return body

    @app.post("/cluster/raft/append")
    async def append(request: Request) -> dict[str, Any]:
        asked = decode_append(await arriving(request))
        speaks_for_itself(request, asked.leader)
        return encode(await rt.raft.handle_append(asked))

    @app.post("/cluster/raft/snapshot")
    async def snapshot(request: Request) -> dict[str, Any]:
        asked = decode(SnapshotRequest, await arriving(request))
        speaks_for_itself(request, asked.leader)
        return encode(await rt.raft.handle_snapshot(asked))

    @app.post("/cluster/certificate/data-key")
    async def data_key(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """A member that keeps the cluster's data asks for a key it lacks (see
        datakey); it is encrypted so that only that node can read it.
        """
        peer = caller(request)
        found = rt.store.get("node", peer.node_id)
        if found is None or not datakey.keeps_keys(Node.model_validate(found), rt.raft.voters):
            raise HTTPException(403, "only nodes that keep the cluster's data hold its key")
        key = rt.vault.ring.get(str(body.get("kid", "")))
        if key is None:
            raise HTTPException(404, "this node does not hold that key")
        rt.audit.record(peer.node_id, "node.data_key", f"node/{peer.node_id}")
        return {"sealed": seal_for(peer.public_key_pem, key.key, body.get("sealing"))}

    @app.post("/cluster/view")
    async def view(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """The leader tells a node that only carries out what it may know (see views).
        Like the consensus messages, only a controller or a fully trusted node may send it.
        """
        asked = decode(ViewRequest, body)
        speaks_for_itself(request, asked.leader)
        told_at_join = bool(rt.identity and rt.identity.membership().get("view_only"))
        if not (told_at_join or rt.restricted):
            # Whoever is trusted keeps the data; nobody takes it away with a view.
            raise HTTPException(409, "this node is part of the consensus")
        answer = await rt.raft.handle_view(asked)
        if answer.success:
            rt.keep_only_the_view()
        return encode(answer)

    @app.post("/cluster/propose")
    async def propose(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """A member asks the leader to change the cluster's data."""
        asking = caller(request).node_id
        if body.get("op") == "voters":
            # The leader changes the voters itself. Taking this from the network would let
            # any member give itself a vote, and with it the CA key.
            rt.audit.record(asking, "cluster.refused", "voters", "refused")
            raise HTTPException(403, "who has a vote is not decided over the network")
        if restricted(rt.store, rt.raft.voters, asking):
            node = rt.store.get("node", asking) or {}
            try:
                reports.check(rt.store, node.get("host_id"), body)
            except reports.Refused as exc:
                log.warning(
                    "refused a change asked for by %s: %s", _one_line(asking), _one_line(exc)
                )
                what = _one_line(f"{body.get('op')} {body.get('kind', '')}")[:80]
                rt.audit.record(asking, "cluster.refused", what, "refused")
                raise HTTPException(403, str(exc)) from exc
        try:
            result = await rt.raft.propose(body)
        except NotLeader as exc:
            raise HTTPException(421, f"leader is {exc.leader}") from exc
        except StaleKey as exc:
            raise HTTPException(409, STALE_KEY) from exc
        return {"result": result, "index": rt.raft.commit_index}

    @app.post("/cluster/island")
    async def island_journal(body: dict[str, Any], request: Request) -> dict[str, Any]:
        """A node that was cut off hands back what it did for its own machine meanwhile;
        the leader records each entry once in the cluster's history (see island).
        """
        from opstend.selfmanage import island

        asking = caller(request).node_id
        if rt.raft.role != Role.LEADER or rt.island.active:
            raise HTTPException(421, f"leader is {rt.raft.leader_id}")
        try:
            recorded = await island.record(rt, asking, body.get("report"))
        except island.Refused as exc:
            log.warning("refused the island journal of %s: %s", _one_line(asking), exc)
            raise HTTPException(422, str(exc)) from exc
        except NotLeader as exc:
            raise HTTPException(421, f"leader is {exc.leader}") from exc
        return {"result": {"recorded": recorded}, "index": rt.raft.commit_index}

    @app.post(bootgate.PATH)
    async def boot_question(request: Request) -> dict[str, Any]:
        """A computer that boots asks which of its applications now run elsewhere
        (`workloads.bootgate`). Only a leader that hears a majority answers: one that
        was cut off may not know what happened since."""
        if rt.raft.role != Role.LEADER or not rt.raft.has_quorum:
            return {"leader": False}
        return {"leader": True, "apps": bootgate.moved_from(rt.store, caller(request).node_id)}

    @app.get(release.PACKAGES)
    async def packages() -> dict[str, Any]:
        """Names and versions of the packages installed here, for the security scan."""
        return release.own_inventory()

    @app.post("/cluster/self-update")
    async def self_update(body: dict[str, Any]) -> dict[str, Any]:
        """The leader asks this node to update itself during a coordinated rollout."""
        from opstend.agent import AgentRunner

        version = str(body.get("version", ""))
        # In the background: the update restarts the very service that is answering.
        try:
            result = await AgentRunner(timeout=90).run(
                [selfupdate.COMMAND, "self-update", "--version", version, "--background"],
                check=False,
            )
        except (ConnectionError, OSError):
            # The update restarts the agent too, sometimes before it answered. Whether
            # it worked shows in the version this node reports next; the leader waits
            # for that.
            return {"code": 0, "output": "the agent restarted while answering"}
        return {"code": result.code, "output": (result.stdout + result.stderr)[-2000:]}

    @app.post("/cluster/exec")
    async def execute(body: dict[str, Any]) -> dict[str, Any]:
        """Run a command for the leader on this node's machine, through the local agent.

        The agent applies its allowlist and deny rules; nothing here widens them.
        """
        import base64

        from opstend.agent import AgentRunner

        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        argv = body.get("argv")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise HTTPException(422, "argv must be a list of strings")
        stdin = body.get("stdin")
        # Up to six hours: storing or unpacking the backup of a large volume, or copying
        # it outside the fleet, takes that long (`backups.STORE_TIMEOUT`).
        timeout = min(float(body.get("timeout") or 120), EXEC_LIMIT)
        data = base64.b64decode(stdin) if isinstance(stdin, str) else None
        if isinstance(body.get("stdin_openbao"), str):
            # This node reads the secret with its own certificate; OpenBao lets it read
            # only what the applications on its machine need, and what was granted.
            from opstend import openbao, secretstore

            try:
                value = await asyncio.to_thread(
                    secretstore.read_as_node, rt, str(body["stdin_openbao"])
                )
            except openbao.Unreachable as exc:
                # Another site may not reach it; the leading node passes it on then.
                raise HTTPException(503, f"OpenBao: {exc}") from exc
            except (openbao.Unavailable, KeyError, OSError) as exc:
                raise HTTPException(409, f"OpenBao: {exc}") from exc
            # Anything sent as stdin comes first (a request on one line), the secret after it.
            data = (data or b"") + value.encode()
        data = rt.before_exec(argv, data)
        # Storing or unpacking a backup is part of a copy: a restart waits for it too.
        stores = argv[1:] == [backups.STORE]
        kept = backups.kept_by(data) if stores else ""
        key = body.get("key")
        mark = inflight.tagged(key if isinstance(key, str) else "", body.get("stoppable") is True)
        agent = AgentRunner(timeout=timeout)
        agent.relay = True
        try:
            forced = inflight.anyway(body.get("anyway") is True)
            with mark, forced, rt.copies.of(kept) if kept else contextlib.nullcontext():
                result = await agent.run(
                    argv,
                    check=False,
                    input_data=data,
                    env={str(k): str(v) for k, v in dict(body.get("env") or {}).items()},
                )
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        except (ConnectionError, OSError) as exc:
            # The agent is restarting (an update) or not running: the caller may try again.
            log.info("the agent did not answer: %s", exc)
            raise HTTPException(503, "the agent of this machine did not answer") from exc
        out: dict[str, Any] = {
            "code": result.code,
            "stdout": result.stdout,
            "stderr": result.stderr,
        }
        if result.about:
            out["about"] = result.about
        return out | ({"stopped": True} if result.stopped else {})

    @app.post("/cluster/exec/attach")
    async def attach(body: dict[str, Any]) -> dict[str, Any]:
        """The leader lost this node while it waited for a package run: the run goes on,
        and this answers with its result. Never starts anything; open to the same nodes
        as `/cluster/exec`."""
        from opstend.agent import AgentRunner

        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        argv, key = body.get("command"), body.get("key")
        if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
            raise HTTPException(422, "a command is needed")
        lost = ConnectionError("no package run to wait for")
        with inflight.tagged(key if isinstance(key, str) else "", False):
            try:
                return await AgentRunner().attach(argv, lost)
            except (ConnectionError, OSError) as exc:
                raise HTTPException(404, "no package run to wait for") from exc

    @app.post(guest_probe.PATH)
    async def guest_answers(body: dict[str, Any], request: Request) -> dict[str, bool]:
        """Whether the node in a machine of this server answers at an address (#923)."""
        if caller(request).node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node asks this")
        node_id, address = str(body.get("node") or ""), str(body.get("address") or "")
        return {"is": await guest_probe.answers(rt, node_id, address)}

    @app.post(reach_probe.PATH)
    async def node_reaches(body: dict[str, Any], request: Request) -> dict[str, bool | None]:
        """Whether this node reaches another node of the fleet at its known address."""
        if caller(request).node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node asks this")
        return {"is": await reach_probe.answers(rt, str(body.get("node") or ""))}

    @app.post("/cluster/commands")
    async def commands(body: dict[str, Any]) -> dict[str, Any]:
        """What runs on this machine for a job's key, and stopping what may be stopped.
        Open to the same nodes as `/cluster/exec`."""
        from opstend.agent import AgentRunner

        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        key = body.get("key")
        if not isinstance(key, str) or not key:
            raise HTTPException(422, "a key is needed")
        try:
            seal = body.get("seal") is True
            found = await AgentRunner().commands(key, body.get("stop") is True, seal)
        except (ConnectionError, OSError, ValueError) as exc:
            raise HTTPException(503, "the agent of this machine did not answer") from exc
        return {"commands": found} | ({"sealed": True} if seal and found is not None else {})

    @app.post("/cluster/recovery/make")
    async def recovery_make() -> dict[str, Any]:
        """A person on another node asked to save OpsTend's state now. Not open to nodes
        that only carry out (see peers).
        """
        if rt.raft.role != Role.LEADER:
            raise HTTPException(421, "not the leader")
        try:
            return await state_copies.make(rt)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/cluster/recovery/copy")
    async def recovery_copy(body: dict[str, Any]) -> Response:
        """The newest copy of the cluster's state. Only the recovery code opens it, so any
        member may keep one, also a node at another site.
        """
        names = state_copies.local_names(rt)
        if not names:
            raise HTTPException(404, "no copy yet")
        return Response(
            state_copies.read(rt, names[-1]),
            media_type="application/octet-stream",
            headers={"x-opstend-name": names[-1]},
        )

    @app.post("/cluster/audit")
    async def audit_log(body: dict[str, Any], request: Request) -> Response:
        """This node's audit log, or only how large it is, for the leader alone: it goes
        into the copy of OpsTend's state (`disaster.auditlogs`).
        """
        if caller(request).node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node takes the audit log")
        if body.get("size_only"):
            return JSONResponse(auditlogs.status(rt))
        packed, cut = await asyncio.to_thread(rt.audit.export_cut, auditlogs.LIMIT)
        return Response(
            packed, media_type="application/gzip", headers={auditlogs.CUT: str(int(cut))}
        )

    @app.post("/cluster/audit/archive")
    async def audit_years(body: dict[str, Any], request: Request) -> Any:
        """The leader asks this node to move finished years of its own audit log out. It
        only says which job: what to do and whether it was approved, this node reads in
        its own state (`disaster.audit_archive`). Nothing is removed on anybody's word.
        """
        if caller(request).node_id != rt.raft.leader_id:
            raise HTTPException(403, "only the leading node asks for this")
        try:
            return await audit_archive.archive_own(rt, str(body.get("job", ""))[:128])
        except audit_archive.Stopped as exc:
            reason = exc.args[0]
            meta = reason.meta() if isinstance(reason, i18n.I18nStr) else None
            answer = {"detail": str(reason), "i18n": meta, "error": exc.error}
            return JSONResponse(answer, status_code=409)

    @app.post("/cluster/recovery/controller")
    async def recovery_controller(body: dict[str, Any]) -> dict[str, Any]:
        """A machine about to be restored as a controller asks first whether the cluster
        still works and whether another machine already is that controller (see
        disaster.guard): who leads, when this node last heard of it, and when a machine
        last joined or was restored as it. Not open to nodes that only carry out (see
        peers).
        """
        raft = rt.raft
        works = raft.has_quorum and not raft.outdated and raft.leader_id
        cluster = restore_guard.leadership(
            rt.store, list(raft.voters), raft.leader_id if works else None, raft.heard_voters()
        )
        return restore_guard.report(rt.store, str(body.get("node", ""))[:128], cluster=cluster)

    @app.post("/cluster/volume/grant")
    async def volume_grant(body: dict[str, Any], request: Request) -> dict[str, str]:
        """The leader allows one node to copy one volume from this machine, once."""
        if caller(request).node_id not in rt.raft.voters:
            raise HTTPException(403, "only the cluster's voters hand out copies")
        return {"ticket": rt.grant_export(str(body.get("volume", "")), str(body.get("node", "")))}

    @app.post("/cluster/volume/export")
    async def volume_export(body: dict[str, Any], request: Request) -> StreamingResponse:
        """Another member copies a workload volume from this machine, with a ticket for
        exactly this copy. Membership alone gives no access to anybody's data.
        """
        from opstend.workloads.stream import export_stream

        if not rt.redeem_export(
            str(body.get("ticket", "")), str(body.get("volume", "")), caller(request).node_id
        ):
            raise HTTPException(403, "no ticket for this copy; update every node to one version")
        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        volume = str(body.get("volume", ""))

        async def delivered() -> AsyncIterator[bytes]:
            key = str(body.get("key") or "")
            with rt.copies.of(volume), inflight.tagged(key, False):  # a restart waits for it
                async for chunk in export_stream(volume, dict(body.get("options") or {})):
                    yield chunk

        return StreamingResponse(delivered(), media_type="application/x-tar")

    @app.post("/cluster/volume/pull")
    async def volume_pull(body: dict[str, Any]) -> dict[str, Any]:
        """The leader asks this node to copy a volume here from another member."""
        if not rt.own_hosts():
            raise HTTPException(403, "this node does not manage its machine")
        try:
            with inflight.tagged(str(body.get("key") or ""), False):
                return await rt.pull_volume_here(
                    str(body.get("volume", "")),
                    str(body.get("source", "")),
                    dict(body.get("export") or {}),
                    dict(body.get("import") or {}),
                    str(body.get("ticket", "")),
                )
        except copying.BrokenOff as exc:  # the leader may ask again
            busy = {copying.BUSY_HEADER: "1"} if isinstance(exc, copying.Busy) else None
            raise HTTPException(503, str(exc)[: transfer.PASSED_ON], headers=busy) from exc
        except (RuntimeError, ConnectionError, OSError, httpx.HTTPError) as exc:
            raise HTTPException(502, str(exc)[: transfer.PASSED_ON]) from exc

    @app.post(firewall_reach.SIGN_INS)
    async def sign_ins() -> dict[str, dict[str, str]]:
        """Where people signed in to OpsTend on this node from, lately: another node asks
        before it turns a Proxmox firewall on. Not open to nodes that only carry out."""
        return {"addresses": firewall_reach.signed_in_from(rt.audit)}

    from opstend.api import console_api

    console_api.cluster_routes(app, rt)
    console_api.cluster_screen_routes(app, rt)
    console_api.cluster_shell_routes(app, rt)

    @app.post("/cluster/join-token")
    async def join_token(body: dict[str, Any]) -> dict[str, str]:
        """A member asks the founding node for a join token while it adds a host."""
        try:
            token = await rt.issue_join_token(
                bool(body.get("external")), str(body.get("trust", "")),
                job=str(body.get("job") or ""),
            )  # fmt: skip
            return {"token": token}
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/cluster/heartbeat")
    async def heartbeat(body: dict[str, Any], request: Request) -> dict[str, Any]:
        if str(body.get("id")) != caller(request).node_id:
            raise HTTPException(403, "a node can only report about itself")
        if request.client:
            rt.seen_from[str(body.get("id"))] = request.client.host
        node = rt.store.get("node", str(body.get("id")))
        if node is None:
            raise HTTPException(404, "unknown node")
        try:
            usage = Usage.model_validate(body.get("usage") or {}).model_dump()
        except ValidationError as exc:
            raise HTTPException(422, "unreadable usage figures") from exc
        node.update(
            last_seen=datetime.now(UTC).isoformat(),
            usage=usage,
            version=str(body.get("version", node.get("version", "")))[:64],
        )
        claimed = body.get("host_id")
        if isinstance(claimed, str) and claimed.startswith("linux:"):
            if not restricted(rt.store, rt.raft.voters, node["id"]):
                node["host_id"] = claimed[:128]
            elif _machine_of(rt, node) == claimed:
                node["host_id"] = claimed
            else:
                who, what = _one_line(node["id"]), _one_line(claimed)
                log.warning("%s may not report the machine %s", who, what)
        # A node says what it can do now; an older version says nothing.
        node["features"] = features_of(body.get("features"))
        node["update_result"] = _update_result(body.get("update_result"))
        node["address_note"] = _address_note(body.get("address_note"))
        node["restart_waits"] = _restart_waits(body.get("restart_waits"))
        node["python"] = _python_of(body.get("python"))
        node["web"] = webauthority.reported(body.get("web"))
        held = body.get("data_keys")
        node["data_keys"] = (
            [k for k in held[:16] if isinstance(k, str) and KEY_ID.fullmatch(k)]
            if isinstance(held, list)
            else []
        )
        have = body.get("recovery_copy")
        node["recovery_copy"] = have if isinstance(have, str) and NAME.fullmatch(have) else None
        if isinstance(body.get("cert_expires"), str):
            node["cert_expires"] = body["cert_expires"][:40]
        if node.get("labels", {}).get("lost") == "yes":
            # Back after a recovery gave up on it: it counts again.
            node["labels"] = {k: v for k, v in node["labels"].items() if k != "lost"}
            node["state"] = "healthy"
        if node.get("state") == "joining":
            node["state"] = "healthy"
        await rt.write({"op": "put", "kind": "node", "id": node["id"], "data": node})
        return {"leader": rt.raft.leader_id, "term": rt.raft.term}

    return app
