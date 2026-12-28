"""Who is on the other end of a cluster connection, and what it may ask for.

TLS already requires a certificate from the cluster CA. That alone is not enough:
a machine that was removed still holds one, and a machine at another site that was
broken into must not be able to command the others. So every request is checked
against the certificate presented on its connection:

* **revoked:** certificates issued before a node was removed are refused, always.
* **restricted:** a node that is only managed (the default at another site) and has no
  vote only carries out. Of everything
  a member can ask for, it may use only what `RESTRICTED_MAY` lists; what it writes
  is checked in `reports`, and data leaves another machine only with a ticket.
* A node may only report about itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import socket
import ssl
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Protocol

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID
from uvicorn.protocols.http.h11_impl import H11Protocol

from opstend.core.models import Trust, trust_of
from opstend.core.store import Store
from opstend.logtext import one_line

REVOKED = "revoked_nodes"  # store meta: node id -> when it was removed
REMOVED = "this node was removed from the cluster"  # what a removed node is told
# Certificates are dated this much before they are issued, to tolerate clocks.
BACKDATE = timedelta(minutes=5)


@dataclass(frozen=True)
class Peer:
    node_id: str
    issued: datetime
    public_key_pem: bytes
    fingerprint: str


def peer_from_der(der: bytes) -> Peer:
    cert = x509.load_der_x509_certificate(der)
    name = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value
    return Peer(
        node_id=str(name),
        issued=cert.not_valid_before_utc + BACKDATE,
        public_key_pem=cert.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        ),
        fingerprint=hashlib.sha256(der).hexdigest(),
    )


log = logging.getLogger("opstend.cluster")


class PeerContext(ssl.SSLContext):
    """For connections to one node: whoever answers has to show that node's certificate.
    A certificate of the cluster alone is not enough: after addresses changed hands,
    another member may answer where this one was asked for.

    OpenSSL refuses another name before this node shows its own certificate. The name
    a certificate is issued for (its common name) and removals are checked after.
    """

    node_id: str
    revoked: Callable[[Peer], bool]

    def wrap_bio(
        self,
        incoming: ssl.MemoryBIO,
        outgoing: ssl.MemoryBIO,
        server_side: bool = False,
        server_hostname: str | bytes | None = None,
        session: ssl.SSLSession | None = None,
    ) -> ssl.SSLObject:
        # Whatever name the caller dials with: what counts is who has to answer.
        return super().wrap_bio(incoming, outgoing, server_side, self._name(), session)

    def wrap_socket(
        self,
        sock: socket.socket,
        server_side: bool = False,
        do_handshake_on_connect: bool = True,
        suppress_ragged_eofs: bool = True,
        server_hostname: str | bytes | None = None,
        session: ssl.SSLSession | None = None,
    ) -> ssl.SSLSocket:
        return super().wrap_socket(
            sock, server_side, do_handshake_on_connect, suppress_ragged_eofs, self._name(), session
        )

    def _name(self) -> str | None:
        return self.node_id if self.check_hostname else None

    def check(self, der: bytes | None) -> None:
        found = peer_from_der(der or b"")
        if found.node_id != self.node_id:
            raise ssl.SSLCertVerificationError(
                f"{found.node_id} answered where {self.node_id} was asked for"
            )
        if self.revoked(found):
            raise ssl.SSLCertVerificationError(
                f"{self.node_id} showed a certificate from before it was removed"
            )


_said: dict[str, str] = {}  # node id -> why its answer was refused, logged once


def _verified(context: ssl.SSLContext, handshake: Callable[[], None], der: Any) -> None:
    assert isinstance(context, PeerContext)  # noqa: S101 - only it uses these classes
    try:
        handshake()
        context.check(der(True))
    except ssl.SSLCertVerificationError as exc:
        why = str(exc.args[-1])
        if _said.get(context.node_id) != why:
            _said[context.node_id] = why
            log.warning("not %s: %s", one_line(context.node_id), one_line(why))
        # httpx and others pass on the text: it has to name the node.
        raise ssl.SSLCertVerificationError(f"not {context.node_id}: {why}") from exc
    _said.pop(context.node_id, None)


class _Object(ssl.SSLObject):
    def do_handshake(self) -> None:
        _verified(self.context, super().do_handshake, self.getpeercert)


class _Socket(ssl.SSLSocket):
    def do_handshake(self, block: bool = False) -> None:
        _verified(self.context, partial(super().do_handshake, block), self.getpeercert)


def peer_context(
    node_id: str, ca: str, revoked: Callable[[Peer], bool] = lambda _: False
) -> PeerContext:
    ctx = PeerContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.verify_flags = ssl.create_default_context().verify_flags
    ctx.load_verify_locations(cafile=ca)
    ctx.node_id, ctx.revoked = node_id, revoked
    ctx.sslobject_class, ctx.sslsocket_class = _Object, _Socket
    try:
        node_id.encode("idna")
    except UnicodeError:  # too long for a host name: checked after the handshake only
        ctx.check_hostname = False
    return ctx


class _Meta(Protocol):
    def meta(self, key: str) -> str | None: ...


def revocations(store: _Meta) -> dict[str, str]:
    return dict(json.loads(store.meta(REVOKED) or "{}"))


def is_revoked(store: _Meta, peer: Peer) -> bool:
    removed = revocations(store).get(peer.node_id)
    # A node that joins again later holds a newer certificate and is welcome.
    return removed is not None and peer.issued <= datetime.fromisoformat(removed)


def restricted(store: Store, voters: list[str], node_id: str) -> bool:
    """Whether this node only carries out: it is only managed and has no vote. A node
    nobody knows counts as restricted.
    """
    if node_id in voters:
        return False
    node = store.get("node", node_id)
    return node is None or trust_of(node.get("labels", {})) == Trust.MANAGED


# Everything a restricted node may ask of another node. Any other path is refused, so a
# new endpoint is closed to it until someone decides otherwise.
RESTRICTED_MAY = (
    "/cluster/heartbeat",  # about itself only
    "/cluster/propose",  # reports about its own machine only (see reports)
    "/cluster/certificate/renew",  # its own, for the same key
    "/cluster/certificate/ca-key",  # refused to anyone without a vote
    "/cluster/volume/export",  # only with a ticket from the leader
    "/cluster/recovery/copy",  # encrypted for the person's recovery code only
    "/cluster/island",  # what it did for its own machine while cut off (see island)
    "/cluster/web-certificate/sign",  # only the names written down for it
    "/cluster/web-certificate/key",  # refused to anyone without a vote
    "/cluster/boot-question",  # about its own machine only (see workloads.bootgate)
    "/cluster/moved",  # where it is reached, itself only (see moved)
)


def now() -> datetime:
    return datetime.now(UTC)


# --- the server side of the connection --------------------------------------------------

Scope = MutableMapping[str, Any]
App = Callable[[Scope, Any, Any], Awaitable[None]]


class Connections:
    """The certificate of every open connection, by the address it came from."""

    def __init__(self) -> None:
        self.peers: dict[tuple[str, int], Peer] = {}

    def protocol(self) -> type[H11Protocol]:
        """An HTTP protocol that notes the certificate of each connection. uvicorn does
        not hand it to the application.
        """
        seen = self.peers

        class WithPeer(H11Protocol):
            def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
                super().connection_made(transport)
                if self.client is None:
                    return
                key = (self.client[0], self.client[1])
                tls = transport.get_extra_info("ssl_object")
                der = tls.getpeercert(binary_form=True) if tls else None
                if der:
                    seen[key] = peer_from_der(der)
                else:
                    seen.pop(key, None)

            def connection_lost(self, exc: Exception | None) -> None:
                if self.client is not None:
                    seen.pop((self.client[0], self.client[1]), None)
                super().connection_lost(exc)

        return WithPeer

    def of(self, scope: Scope) -> Peer | None:
        client = scope.get("client")
        return self.peers.get((client[0], client[1])) if client else None
