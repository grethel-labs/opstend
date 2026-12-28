"""Two machines must never be the same controller.

A restore gives a new machine the name and the cluster identity of a lost controller
(see rebuild). If that controller still runs, or another machine was already restored
or joined as it, two machines would claim one vote: split votes, logs that diverge.
So before anything is written, the restoring machine looks, with the copy's own
certificate authority and a certificate for the controller it is about to become:

First of all, a restore from a copy is never the way while the cluster still works: it
would start a new history and undo whatever the cluster decided since the copy was
made. When another node of the copy reports a leader that a majority follows,
the restore is refused and the person is shown how to replace the controller instead.
When the cluster does not work, the restoring machine looks for the controller itself:

1. **Its last address.** Whatever answers on the controller's cluster port shows its
   certificate. One issued by the cluster's authority to that controller means it still
   runs. Anything else (nothing, another node, another program) is fine to replace.
2. **The other nodes of the copy**, its controllers first, then the others it knows
   (at most `ASK_AT_MOST`, the ones seen last first): a copy made right after a restore
   or `recovery quorum` names this controller as the only one, while the others may run
   the cluster again by now. Each that answers says when it last heard of
   that controller and when a machine last joined or was restored as it
   (`ARRIVALS`, kept in the replicated state). Heard of less than `RECENT` ago means
   another machine still runs as it; an arrival after the copy was made means another
   machine is it now.

A refusal says what was found and what to do; there is no way to skip it. Every
refusal rests on something a machine of the cluster said, and each has a way out that
needs no override: replace the controller in the working cluster, switch the other
machine off, wait until it is no longer heard of, or restore from a newer copy. Restoring past such a finding would only make two machines
with one identity. When nothing could be asked, the restore goes on and says so.
"""

from __future__ import annotations

import hashlib
import json
import socket
import ssl
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.x509.oid import NameOID

from opstend.cluster.peers import peer_context
from opstend.core.store import Store
from opstend.i18n import tr, trn

ARRIVALS = "arrivals"  # store meta: node id -> how and when a machine last became it
CLUSTER_PORT = 47471
CONNECT_TIMEOUT = 3.0  # seconds for one address to answer
ASK_TIMEOUT = 5.0  # seconds for another controller to say what it knows
ASK_AT_MOST = 32  # nodes asked in all: the copy's controllers, then those seen last
RECENT = 90  # seconds: a node not heard of for longer counts as down (see runtime)
PATH = "/cluster/recovery/controller"
MACHINE_ID = (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id"))


class Refused(RuntimeError):
    """Another machine is, or was after the copy, the controller to be restored."""


class Network(Protocol):
    def identity_at(self, host: str, port: int) -> str | None:
        """The node a certificate of the cluster names at this address; "" when
        something else answers; None when nothing answers.
        """

    def ask(self, url: str, node_id: str, of: str) -> dict[str, Any] | None:
        """What the controller at `url` knows about `node_id`; None without an answer."""


@dataclass
class Checked:
    """What could be asked before a restore, and found nothing against it."""

    node: str
    asked: list[str] = field(default_factory=list)

    def note(self) -> str:
        if self.asked:
            return tr(
                "Checked with {controllers}: no other machine is {name}.",
                controllers=", ".join(self.asked),
                name=self.node,
            )
        return tr(
            "Could not check whether another machine already is {name}: nothing answers as it at its last address, and no other node of the cluster could be asked. Make sure the old machine stays switched off.",
            name=self.node,
        )


def machine() -> str:
    """This machine, without giving its machine id away."""
    for path in MACHINE_ID:
        try:
            found = path.read_text().strip()
        except OSError:
            continue
        if found:
            return hashlib.sha256(b"opstend machine " + found.encode()).hexdigest()[:16]
    return ""


def arrival(store: Store, node_id: str, how: str, address: str, at: datetime | None = None) -> str:
    """The value of `ARRIVALS` once a machine has joined or was restored as `node_id`."""
    found = dict(json.loads(store.meta(ARRIVALS) or "{}"))
    found[node_id] = {
        "how": how,
        "at": (at or datetime.now(UTC)).isoformat(),
        "address": address,
        "machine": machine() if how == "restored" else "",
    }
    return json.dumps(found, sort_keys=True)


def leadership(
    store: Store, voters: list[str], leader: str | None, heard: list[str] | None = None
) -> dict[str, Any]:
    """Who leads the cluster as this node sees it, and how many controllers are there.
    `leader` is None when this node knows of no leader that a majority follows. The
    leader itself passes the voters it `heard` lately; a follower counts what the
    replicated states say, which may be up to a minute and a half behind.
    """
    healthy = [v for v in voters if (store.get("node", v) or {}).get("state") == "healthy"]
    named = (store.get("node", leader) or {}).get("name") if leader else None
    return {
        "leader": leader,
        "leader_name": str(named or leader or ""),
        "healthy": len(heard) if heard else len(healthy),
        "controllers": len(voters),
        "heard_by_leader": bool(heard),
    }


def report(
    store: Store, node_id: str, now: datetime | None = None, cluster: dict[str, Any] | None = None
) -> dict[str, Any]:
    """What this node knows about `node_id`, for a machine about to be restored as it,
    and whether the cluster works (`leadership`).
    """
    node = store.get("node", node_id)
    arrived = dict(json.loads(store.meta(ARRIVALS) or "{}")).get(node_id)
    if node is None:
        return {"known": False, "arrival": arrived, "cluster": cluster}
    seen: float | None = None
    try:
        last = datetime.fromisoformat(str(node.get("last_seen")))
        seen = max(0.0, ((now or datetime.now(UTC)) - last).total_seconds())
    except ValueError:
        pass
    return {
        "known": True,
        "address": str(node.get("address", "")),
        "lost": node.get("labels", {}).get("lost") == "yes",
        "seen_seconds_ago": seen,
        "arrival": arrived,
        "cluster": cluster,
    }


def _host_port(url: str) -> tuple[str, int] | None:
    try:
        parts = urlsplit(url if "//" in url else f"//{url}")
        port = parts.port
    except ValueError:
        return None
    return (parts.hostname, port or CLUSTER_PORT) if parts.hostname else None


def _addresses(payload: dict[str, Any], me: str) -> list[tuple[str, int]]:
    """Where the controller `me` was last known to listen."""
    peers = json.loads(payload["state"]["meta"].get("peers") or "{}")
    found = []
    if (where := _host_port(str(peers.get(me, "")))) is not None:
        found.append(where)
    port = found[0][1] if found else CLUSTER_PORT
    address = str(payload["state"]["docs"]["node"].get(me, {}).get("address", ""))
    if address and (address.strip("[]"), port) not in found:
        found.append((address.strip("[]"), port))
    return found


def _to_ask(payload: dict[str, Any], me: str, peers: dict[str, Any]) -> list[str]:
    """The nodes to ask: the copy's controllers, then the other nodes it knows, the ones
    seen last first, at most `ASK_AT_MOST` in all."""
    nodes = payload["state"]["docs"]["node"]
    voters = [v for v in payload["voters"] if v != me and peers.get(v)]
    rest = sorted(
        (n for n in peers if n != me and n not in voters and peers.get(n)),
        key=lambda n: str((nodes.get(n) or {}).get("last_seen") or "")[:19],
        reverse=True,
    )
    return (voters + rest)[:ASK_AT_MOST]


def _created(payload: dict[str, Any]) -> datetime | None:
    try:
        created = datetime.fromisoformat(str(payload.get("created")))
    except ValueError:
        return None
    return created if created.tzinfo else created.replace(tzinfo=UTC)


def check(
    payload: dict[str, Any], me: str, network: Network, here: str = "", address: str = ""
) -> Checked:
    """Refuse (`Refused`) when another machine is, or after the copy became, `me`.
    `here` and `address` say which machine asks: the one a restore after the copy was
    made on is no other machine (its data directory was cleared, say). Clones of one
    template may share a machine id, so both must match.
    """
    nodes = payload["state"]["docs"]["node"]
    name = str(nodes.get(me, {}).get("name") or me.removeprefix("node-"))
    peers = json.loads(payload["state"]["meta"].get("peers") or "{}")
    others = _to_ask(payload, me, peers)
    addresses = _addresses(payload, me)
    with ThreadPoolExecutor(max_workers=16) as pool:
        identities = list(pool.map(lambda a: network.identity_at(*a), addresses))
        answers = list(pool.map(lambda v: network.ask(str(peers[v]), me, v), others))
    asked = {
        str(nodes.get(v, {}).get("name") or v): answer
        for v, answer in zip(others, answers, strict=True)
        if isinstance(answer, dict)
    }
    # The most useful first: while the cluster works, a copy is not the way at all. The
    # leader's own count, if it answered, is the one to tell.
    working = sorted(
        (c for a in asked.values() if isinstance(c := a.get("cluster"), dict) and c.get("leader")),
        key=lambda c: not c.get("heard_by_leader"),
    )
    if working:
        cluster = working[0]
        raise Refused(
            tr(
                "The cluster still works: {leader} leads it with {healthy} of {controllers} controllers. Do not restore from a copy: it would undo what the cluster decided since the copy was made. To replace {name}, open Cluster and roles, choose Remove next to it and approve, then add the new machine with Connect a node.",
                leader=str(cluster.get("leader_name") or cluster["leader"])[:64],
                healthy=int(cluster.get("healthy") or 0),
                controllers=int(cluster.get("controllers") or 0),
                name=name,
            )
        )
    for (host, _), identity in zip(addresses, identities, strict=True):
        if identity == me:
            raise Refused(
                tr(
                    "{name} still answers at {address} as this controller. Restore it only when that machine is switched off for good: stop OpsTend there or switch it off, then try again.",
                    name=name,
                    address=host,
                )
            )
    for other, answer in asked.items():
        seen = answer.get("seen_seconds_ago")
        if answer.get("known") and not answer.get("lost") and isinstance(seen, (int, float)):
            if seen < RECENT:
                raise Refused(
                    trn(
                        "{peer} heard from {name} at {address} {seconds} second ago: another machine still runs as this controller. Restore it only when that machine is switched off for good: stop OpsTend there or switch it off, wait two minutes, then try again.",
                        "{peer} heard from {name} at {address} {seconds} seconds ago: another machine still runs as this controller. Restore it only when that machine is switched off for good: stop OpsTend there or switch it off, wait two minutes, then try again.",
                        by="seconds",
                        peer=other,
                        name=name,
                        address=str(answer.get("address", ""))[:255],
                        seconds=int(seen),
                    )
                )
    created = _created(payload)
    for other, answer in asked.items():
        found = answer.get("arrival")
        if not isinstance(found, dict) or created is None:
            continue
        try:
            when = datetime.fromisoformat(str(found.get("at")))
        except ValueError:
            continue
        when = when if when.tzinfo else when.replace(tzinfo=UTC)
        there = str(found.get("address", ""))[:255]
        if when <= created or (here and found.get("machine") == here and there == address):
            continue  # the copy knows of it, or it was this very machine
        at = when.astimezone(UTC)
        if found.get("how") == "joined":
            raise Refused(
                tr(
                    "{name} joined the cluster again from {address} on {when:%Y-%m-%d %H:%M} UTC, after this copy was made; {other} says so. Two machines cannot be the same controller. If that machine is gone for good, restore from a newer copy: {other} keeps them in /var/lib/opstend/recovery/.",
                    name=name,
                    address=there,
                    when=at,
                    other=other,
                )
            )
        raise Refused(
            tr(
                "{name} was already restored on another machine ({address}) on {when:%Y-%m-%d %H:%M} UTC, after this copy was made; {other} says so. Two machines cannot be the same controller. If that machine is gone for good, restore from a newer copy: {other} keeps them in /var/lib/opstend/recovery/.",
                name=name,
                address=there,
                when=at,
                other=other,
            )
        )
    return Checked(name, sorted(asked))


def _subject(der: bytes, ca_pem: bytes) -> str:
    """The node a certificate names, if the cluster's authority issued it; else ""."""
    try:
        cert = x509.load_der_x509_certificate(der)
        cert.verify_directly_issued_by(x509.load_pem_x509_certificate(ca_pem))
        return str(cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value)
    except (ValueError, TypeError, IndexError, InvalidSignature):
        # Not a certificate of this cluster: something else answers.
        return ""


class ClusterNetwork:
    """The real network, as the controller about to be restored: its key and a
    certificate the copy's authority issued for it.
    """

    def __init__(self, ca_pem: bytes, cert_pem: bytes, key_pem: bytes) -> None:
        self.ca_pem = ca_pem
        self._cert, self._key = cert_pem, key_pem
        probe = ssl.create_default_context()
        probe.minimum_version = ssl.TLSVersion.TLSv1_3  # as the cluster port
        # Only read here; the certificate is checked against the authority after.
        probe.check_hostname = False
        probe.verify_mode = ssl.CERT_NONE
        self._load(probe)
        self.probe = probe

    def _load(self, ctx: ssl.SSLContext) -> None:
        # ssl loads a key only from a file: one of its own, gone once it is loaded.
        with tempfile.TemporaryDirectory(prefix="opstend-restore-") as folder:
            cert, key = Path(folder, "node.crt"), Path(folder, "node.key")
            cert.write_bytes(self._cert)
            key.touch(mode=0o600)
            key.write_bytes(self._key)
            ctx.load_cert_chain(str(cert), str(key))

    def _asking(self, of: str) -> ssl.SSLContext:
        """For a question to the node `of`, which nobody else may answer for."""
        with tempfile.TemporaryDirectory(prefix="opstend-restore-") as folder:
            ca = Path(folder, "ca.crt")
            ca.write_bytes(self.ca_pem)
            ctx = peer_context(of, str(ca))
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        self._load(ctx)
        return ctx

    def identity_at(self, host: str, port: int) -> str | None:
        try:
            with (
                socket.create_connection((host, port), timeout=CONNECT_TIMEOUT) as raw,
                self.probe.wrap_socket(raw) as tls,
            ):
                der = tls.getpeercert(binary_form=True)
        except (OSError, ssl.SSLError, ValueError):
            return None
        return _subject(der, self.ca_pem) if der else ""

    def ask(self, url: str, node_id: str, of: str) -> dict[str, Any] | None:
        try:
            with httpx.Client(verify=self._asking(of), timeout=ASK_TIMEOUT) as client:
                answer = client.post(f"{url.rstrip('/')}{PATH}", json={"node": node_id})
            if answer.status_code != 200:  # an older version, or it would not say
                return None
            found = answer.json()
        except (httpx.HTTPError, OSError, ssl.SSLError, ValueError):
            return None
        return found if isinstance(found, dict) else None
