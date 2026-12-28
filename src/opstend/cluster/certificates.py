"""Keep node certificates valid, and the cluster CA where it is needed.

Node certificates are short-lived. Each node renews its own, with the same key, well
before it runs out. Nodes that hold the CA key sign for themselves; the others ask
one of them. The CA key is held by the voters, so that losing or retiring the node
that created the cluster does not end it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from opstend.cluster.enrollment import ClusterCA, EnrollmentError, make_csr
from opstend.cluster.peers import Peer
from opstend.secrets import offer, open_sealed, seal_for

if TYPE_CHECKING:
    from opstend.cluster.node import Identity
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.certificates")

# Renew this many days before the end, spread by node so they do not all renew at once.
RENEW_DAYS = 30
SPREAD_DAYS = 10


def expires(identity: Identity) -> datetime:
    cert = x509.load_pem_x509_certificate(identity.path("node.crt").read_bytes())
    return cert.not_valid_after_utc


def window(node_id: str, days: int | None = None) -> int:
    if days is not None:
        return days
    return RENEW_DAYS + hashlib.sha256(node_id.encode()).digest()[0] % SPREAD_DAYS


def private_key(identity: Identity) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(identity.path("node.key").read_bytes(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise EnrollmentError("the node key must be an EC key")
    return key


def request(identity: Identity, node_id: str) -> bytes:
    """A certificate request for the key the node already has: secrets sealed to it
    stay readable, and a signer can check it against the certificate in use.
    """
    cert = x509.load_pem_x509_certificate(identity.path("node.crt").read_bytes())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    names = [str(n.value) for n in san if str(n.value) != node_id]
    return make_csr(private_key(identity), node_id, names)


def sign_renewal(ca: ClusterCA, csr_pem: bytes, peer: Peer) -> bytes:
    """Sign only what renews the very certificate the request came with."""
    csr = x509.load_pem_x509_csr(csr_pem)
    name = csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    public = csr.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    if str(name) != peer.node_id or public != peer.public_key_pem:
        raise EnrollmentError("a node can only renew its own certificate")
    return ca.sign(csr_pem)


def _write(path: Path, data: bytes) -> None:
    """Replace a file in one step: a half-written certificate would cut the node off.
    Only the service needs to read these files.
    """
    temporary = path.with_suffix(path.suffix + ".new")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(temporary, 0o600)  # also when a leftover file had other rights
    os.replace(temporary, path)


def _holders(rt: Runtime) -> list[tuple[str, str]]:
    """The other voters and their addresses; any of them may hold the CA key."""
    peers: dict[str, str] = json.loads(rt.store.meta("peers") or "{}")
    return [(v, peers[v]) for v in rt.raft.voters if v in peers and v != rt.config.node.id]


async def _ask(rt: Runtime, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
    assert rt.identity is not None  # noqa: S101 - only called on cluster nodes
    for voter, url in _holders(rt):
        try:
            async with httpx.AsyncClient(verify=rt.identity.client_context(voter), timeout=10) as c:
                response = await c.post(f"{url}{path}", json=body)
            if response.status_code == 200:
                data: dict[str, Any] = response.json()
                return data
        except httpx.HTTPError as exc:
            log.info("%s did not answer: %s", url, exc)
    return None


async def renew_if_due(rt: Runtime, within_days: int | None = None) -> bool:
    """Replace this node's certificate when it nears its end. True if it was replaced."""
    identity = rt.identity
    if identity is None or not identity.exists:
        return False
    current = identity.path("node.crt").read_bytes()
    node_id = rt.config.node.id
    if not ClusterCA.needs_renewal(current, window(node_id, within_days)):
        return False
    csr = request(identity, node_id)
    ca = identity.ca()
    if ca is not None:
        renewed = ca.sign(csr)
    else:
        answer = await _ask(rt, "/cluster/certificate/renew", {"csr": csr.decode()})
        if answer is None:
            log.warning("no voter could renew this node's certificate; trying again later")
            return False
        renewed = str(answer["cert"]).encode()
    from opstend.cluster.node import check_issued

    check_issued(identity.path("ca.crt").read_bytes(), renewed, private_key(identity), node_id)
    _write(identity.path("node.crt"), renewed)
    rt.reload_tls()
    log.info("renewed this node's certificate; it is valid until %s", expires(identity))
    return True


def share_ca_key(identity: Identity, peer: Peer, offered: Any = None) -> dict[str, Any] | None:
    path = identity.path("ca.key")
    return seal_for(peer.public_key_pem, path.read_bytes(), offered) if path.exists() else None


async def fetch_ca_key(rt: Runtime) -> bool:
    """A voter without the CA key gets it from a voter that has it."""
    identity = rt.identity
    if identity is None or identity.path("ca.key").exists():
        return False
    if rt.config.node.id not in rt.raft.voters:
        return False
    sealing, kem_key = offer()
    answer = await _ask(rt, "/cluster/certificate/ca-key", {"sealing": sealing})
    if answer is None:
        return False
    key = open_sealed(private_key(identity), answer["sealed"], kem_key)
    # It must be the key of the CA this node already trusts.
    ClusterCA(identity.path("ca.crt").read_bytes(), key).check_pair()
    _write(identity.path("ca.key"), key)
    log.info("this node now holds the cluster CA key, as a voter")
    return True
