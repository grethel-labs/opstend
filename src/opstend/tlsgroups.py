"""Key exchange groups for OpsTend's TLS: post-quantum hybrid first.

The group decides how the two sides agree on the keys of a connection. A recording of
traffic agreed with a classical group (X25519, P-256) could be opened later by a
quantum computer; the hybrid group ``X25519MLKEM768`` combines X25519 with ML-KEM-768
and stays closed as long as either holds.

* **Between nodes** (the cluster port, mutual TLS): only the hybrid group. Every node
  brings the same OpenSSL with its own Python, so nothing older has to be served there.
  Each node says in its feature list (`FEATURE`) that its OpenSSL has the hybrid group;
  as long as one node does not (a node of an earlier version during a rolling update, or
  one that runs on its distribution's older OpenSSL), the others also accept classical
  groups, so that no node loses contact. Nodes that can do the hybrid group still agree
  on it among themselves. ``cluster.post_quantum: preferred`` allows classical groups on
  a node regardless.
* **Browsers and other clients** (the web port): the hybrid group first, X25519 and the
  NIST curves still accepted, so older clients keep working.

Choosing groups per connection needs ``SSLContext.set_groups`` (Python 3.15 and later).
With an earlier Python both ports use OpenSSL's own list; from OpenSSL 3.5 on that list
also puts the hybrid group first, so OpsTend's nodes agree on it, but the cluster port
cannot refuse a classical-only client. `enforced()` says which case applies.
"""

from __future__ import annotations

import functools
import logging
import ssl
from collections.abc import Iterable
from typing import Any

log = logging.getLogger("opstend.tls")

HYBRID = "X25519MLKEM768"
FEATURE = "pqtls"  # in a node's feature list: its OpenSSL has the hybrid group
# OpenSSL's group list syntax: "?" skips a group this OpenSSL does not know, "/" starts
# a group of lower preference (the server asks the client again rather than settle for
# a classical group, if the client can do the hybrid one at all).
PUBLIC = f"?{HYBRID} / X25519:?secp256r1:?secp384r1"
# The same order when a node may fall back (`cluster.post_quantum: preferred`).
PREFERRED = PUBLIC

# TLS's numbers for the groups, as they appear in a ServerHello.
GROUP_IDS = {0x11EC: HYBRID, 0x001D: "X25519", 0x0017: "secp256r1", 0x0018: "secp384r1"}


def can_choose() -> bool:
    """Whether this Python lets OpsTend set the groups of one connection."""
    return hasattr(ssl.SSLContext, "set_groups")


@functools.cache
def hybrid_available() -> bool:
    """Whether this OpenSSL offers the hybrid group (OpenSSL 3.5 and later)."""
    probe = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    get_groups = getattr(probe, "get_groups", None)
    if get_groups is not None:
        return HYBRID in get_groups()
    return ssl.OPENSSL_VERSION_INFO >= (3, 5)


def _set(ctx: ssl.SSLContext, groups: str) -> None:
    setter = getattr(ctx, "set_groups", None)  # Python 3.15 and later
    if setter is not None:
        setter(groups)


def cluster(ctx: ssl.SSLContext, require: bool = True) -> ssl.SSLContext:
    """Groups for the cluster port (server) and for connections to it (client)."""
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    if can_choose():
        _set(ctx, HYBRID if require and hybrid_available() else PREFERRED)
    return ctx


def public(ctx: ssl.SSLContext) -> ssl.SSLContext:
    """Groups for the web port: the hybrid one first, classical ones still accepted."""
    if can_choose():
        _set(ctx, PUBLIC)
    return ctx


def enforced(require: bool = True) -> bool:
    """Whether the cluster port of this node refuses a client without the hybrid group."""
    return require and can_choose() and hybrid_available()


def describe(require: bool = True, waiting: Iterable[str] = ()) -> str:
    """One line for the log. `waiting` names the nodes that cannot do the hybrid group
    yet, which is why the cluster port does not require it although configured to.
    """
    if not hybrid_available():
        return "this OpenSSL has no post-quantum key exchange; TLS uses classical groups"
    if enforced(require):
        return f"cluster TLS requires {HYBRID}; the web port prefers it"
    if not require and (names := sorted(waiting)):
        return (
            f"cluster TLS prefers {HYBRID} until every node can do it (not yet: "
            f"{', '.join(names)}); so does the web port"
        )
    if not require:
        return f"cluster TLS prefers {HYBRID} (post_quantum: preferred); so does the web port"
    return (
        f"TLS prefers {HYBRID} on both ports; this Python cannot refuse classical groups "
        "on the cluster port (that needs Python 3.15)"
    )


def load_public(config: Any) -> None:
    """Load a uvicorn configuration for the web port and set its groups."""
    config.load()
    if config.ssl is not None:
        public(config.ssl)


def load_cluster(config: Any, ctx: ssl.SSLContext) -> None:
    """Load a uvicorn configuration for the cluster port with OpsTend's own context."""
    config.load()
    config.ssl = ctx


def strict_between(features: list[list[str]], configured: bool = True) -> bool:
    """Whether the cluster port may refuse classical groups, given the feature lists of
    all nodes: only when it is configured so and every node can do the hybrid group.
    """
    return configured and all(FEATURE in found for found in features)
