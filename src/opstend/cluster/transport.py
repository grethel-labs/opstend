"""Raft and cluster messages over mutual TLS.

Every node serves `/cluster/*` on its cluster port and accepts only clients
with a certificate from the cluster CA. The node id in the certificate must
match the sender id in the message, so a node cannot speak for another.
"""

from __future__ import annotations

import ssl
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from pathlib import Path
from typing import Any

import httpx

from opstend.cluster.consensus import (
    AppendRequest,
    AppendResponse,
    Entry,
    SnapshotRequest,
    ViewRequest,
    VoteRequest,
    VoteResponse,
)


def client_context(ca: Path, cert: Path, key: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=str(ca))
    ctx.load_cert_chain(str(cert), str(key))
    ctx.check_hostname = False  # peers are identified by the certificate's node id
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def _fields(obj: Any) -> Any:
    """A message as a dict, without copying what it carries (`asdict` would copy a whole
    snapshot, and fails on values that cannot be copied)."""
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _fields(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, list):
        return [_fields(v) for v in obj]
    return obj


def encode(obj: Any) -> dict[str, Any]:
    data: dict[str, Any] = _fields(obj)
    # A cluster that never needed recovery sends what older versions understand, so
    # that nodes can be updated one after the other.
    if data.get("history") == 0:
        del data["history"]
    return data


def decode[T](kind: type[T], data: dict[str, Any]) -> T:
    """Build a message; fields a newer version added are left out."""
    known = {f.name for f in fields(kind)}  # type: ignore[arg-type]
    return kind(**{k: v for k, v in data.items() if k in known})


def decode_append(data: dict[str, Any]) -> AppendRequest:
    request = decode(AppendRequest, data)
    request.entries = [Entry(**e) for e in data.get("entries", [])]
    return request


class HttpTransport:
    def __init__(
        self,
        peers: dict[str, str],
        ctx: ssl.SSLContext | None,
        timeout: float = 5.0,
        refused: Callable[[str], None] | None = None,
    ) -> None:
        self.peers = peers
        self.refused = refused
        # `timeout` is for reaching a peer. How long a message may take depends on its
        # size, which only the caller knows; every caller sets its own deadline.
        self.client = httpx.AsyncClient(
            verify=ctx if ctx else True,
            timeout=httpx.Timeout(None, connect=timeout),
            cert=None,
        )

    async def _post(self, peer: str, path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        base = self.peers.get(peer)
        if not base:
            return None
        resp = await self.client.post(f"{base}{path}", json=body)
        if resp.status_code == 403 and self.refused is not None:
            self.refused(str(resp.json().get("detail", "")))
        if resp.status_code != 200:
            return None
        data: dict[str, Any] = resp.json()
        return data

    async def vote(self, peer: str, req: VoteRequest) -> VoteResponse | None:
        data = await self._post(peer, "/cluster/raft/vote", encode(req))
        return decode(VoteResponse, data) if data else None

    async def append(self, peer: str, req: AppendRequest) -> AppendResponse | None:
        data = await self._post(peer, "/cluster/raft/append", encode(req))
        return decode(AppendResponse, data) if data else None

    async def snapshot(self, peer: str, req: SnapshotRequest) -> AppendResponse | None:
        data = await self._post(peer, "/cluster/raft/snapshot", encode(req))
        return decode(AppendResponse, data) if data else None

    async def view(self, peer: str, req: ViewRequest) -> AppendResponse | None:
        data = await self._post(peer, "/cluster/view", encode(req))
        return decode(AppendResponse, data) if data else None


class LocalTransport:
    """Single-node cluster: no peers to talk to."""

    async def vote(self, peer: str, req: VoteRequest) -> VoteResponse | None:
        return None

    async def append(self, peer: str, req: AppendRequest) -> AppendResponse | None:
        return None

    async def snapshot(self, peer: str, req: SnapshotRequest) -> AppendResponse | None:
        return None
