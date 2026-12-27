"""What a node that only carries out is given instead of the cluster's data.

Such a node (at another site, without a vote) is not part of the consensus. It keeps no
copy of the cluster's data and has no key to its secrets: the leader sends it a **view**
with what it needs to do its part - its own applications and how to check them, who the
other nodes are, and which certificates are no longer welcome. Whoever breaks into it
finds that and nothing else: no accounts, no tokens, no secrets, nobody else's apps.

Everything it is asked to do arrives as a command from a controller, with the secrets
that command needs, and what it reports is checked as before (see `reports`).
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from opstend.core.models import Trust, trust_of
from opstend.core.policy import APART, ISLAND_BACKUPS, OWN_UPDATE_WAIT, Policy
from opstend.core.store import Store

FEATURE = "view"  # a node whose version can live from a view
# Facts about the cluster as a whole that every node may know.
SHARED_META = (
    "peers",
    "revoked_nodes",
    "site.name",
    "disaster.latest",
    "followed_addresses",  # `cluster.addresses`: the node that moved has to learn it too
    "address_moves",
)
# Where the secrets are kept, so that a node can read those of its own applications with
# its own certificate (`secretstore.read_as_node`): the address and the certificate to
# trust, nothing that signs anybody in. OpenBao itself decides what a node may read.
WHERE_KEPT = "secrets.provider"  # `secretstore.CONFIG`
WHERE_KEPT_FIELDS = ("provider", "address", "ca_pem", "active")
# What a node needs to know about the others: who they are and whether they may vote.
OTHER_NODE = ("id", "name", "address", "site", "labels", "state", "voter", "version",
              "host_id", "features")  # fmt: skip


def lives_from_views(node: dict[str, Any] | None, voters: list[str]) -> bool:
    """Whether this node gets views: it only carries out, and its version can."""
    if node is None or node.get("id") in voters:
        return False
    return trust_of(node.get("labels", {})) == Trust.MANAGED and FEATURE in node.get("features", [])


def view_for(store: Store, node_id: str) -> dict[str, Any]:
    """The cluster's data as node `node_id` may know it, in the form of a snapshot."""
    nodes = {d["id"]: d for d in store.list("node")}
    mine = nodes.get(node_id) or {}
    host = mine.get("host_id")
    docs: dict[str, dict[str, Any]] = {
        "node": {
            key: doc if key == node_id else {f: doc[f] for f in OTHER_NODE if f in doc}
            for key, doc in nodes.items()
        }
    }
    # Public: the authority's certificate and which names each node may have.
    if authority := store.get("web_authority", "current"):
        docs["web_authority"] = {"current": authority}
    if host:
        own = store.get("host", host)
        if own is not None:
            docs["host"] = {host: own}
        # Its applications, and those moved away whose old copy it has to stop.
        workloads = {
            w["id"]: w
            for w in store.list("workload")
            if (w.get("host_id") == host and w.get("state") != "removed")
            or host in w.get("abandoned_on", [])
        }
        docs["workload"] = workloads
        wanted = {w.get("adapter") for w in workloads.values()}
        docs["adapter"] = {a["id"]: a for a in store.list("adapter") if a["id"] in wanted}
        # All of its machine's services, also those of applications that are gone: the
        # node removes the entries it no longer watches.
        docs["service"] = {
            s["id"]: s
            for s in store.list("service")
            if s.get("host_id") == host or s.get("workload_id") in workloads
        }
    meta = {key: value for key in SHARED_META if (value := store.meta(key)) is not None}
    # What OpsTend may do without asking: a node cut off from the cluster acts within it
    # for its own machine (see selfmanage.island). Nothing in it is secret.
    meta["policy"] = store.meta("policy") or Policy().model_dump_json(exclude=set(APART))
    if (backups := store.meta(ISLAND_BACKUPS)) is not None:
        meta[ISLAND_BACKUPS] = backups
    if raw := store.meta(WHERE_KEPT):
        found = json.loads(raw)
        meta[WHERE_KEPT] = json.dumps({k: found[k] for k in WHERE_KEPT_FIELDS if k in found})
    if (wait := store.meta(OWN_UPDATE_WAIT)) is not None:
        meta[OWN_UPDATE_WAIT] = wait
    return {"docs": {k: v for k, v in docs.items() if v}, "meta": meta}


def digest(view: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(view, sort_keys=True).encode()).hexdigest()
