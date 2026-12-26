"""Replacing the data key, the key every stored secret is sealed with.

Do it after removing a machine you no longer trust: it held the key. The new key
protects what is stored from then on. What somebody may already have read is not made
secret again: those passwords have to be changed themselves.

Nothing may ever become unreadable, so it goes in steps:

1. **Announce.** The leader makes the new key and names it in the cluster's data. Every
   node that keeps the data fetches it, sealed for its own certificate. Nothing is
   sealed with it yet.
2. **Switch.** Once every reachable controller holds it (and a majority of them), all
   secrets are sealed anew and the current key changes, in one step. A secret changed
   meanwhile keeps what it has and follows in step 3, as does what was typed for a job
   that waits for approval.
3. **Settle.** Nothing sealed with an older key is accepted any more. What was left
   over is sealed anew. A node drops the old key only once nothing in its own copy
   needs it. A node that was away fetches the new key when it returns.

If the leader stops during step 1 and no reachable node holds the announced key,
another one is announced; nothing depended on the lost one.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

import httpx

from opstend import i18n
from opstend.cluster import certificates, views
from opstend.cluster.consensus import Role
from opstend.core.models import Node, NodeState, Trust, trust_of, utcnow
from opstend.i18n import joined, tr, trn
from opstend.secrets import (
    META,
    WAITING_KINDS,
    DataKey,
    MissingKey,
    keys_in_use,
    offer,
    open_sealed,
    sealed_here,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.datakey")

FEATURE = "rekey"  # from this version on, a node understands the switch
# From this version on, a node seals what waits for a job's approval anew, keeps the older
# key while it needs it, and as the leader waits with the switch for nodes that do not.
RESEAL_FEATURE = "reseal-waiting"


def keeps_keys(node: Node, voters: list[str]) -> bool:
    """Whether this node keeps the cluster's data and so the key to its secrets."""
    return not views.lives_from_views(node.model_dump(mode="json"), voters) and (
        node.id in voters or trust_of(node.labels) == Trust.MEMBER
    )


def _without(rt: Runtime, feature: str) -> str:
    """The names of the nodes that keep the key and lack `feature`."""
    voters = list(rt.raft.voters)
    return ", ".join(
        sorted(
            n.name
            for n in rt.fleet().nodes()
            if keeps_keys(n, voters) and feature not in n.features
        )
    )


def blockers(rt: Runtime) -> list[str]:
    """What stands in the way of replacing the key."""
    if rt.demo:
        return []
    if old := _without(rt, FEATURE):
        return [
            tr(
                "Update OpsTend on these nodes first, or remove them: {names}. An older version "
                "would not follow the change.",
                names=old,
            )
        ]
    return waiting_blockers(rt)


def waiting_blockers(rt: Runtime) -> list[str]:
    """While something typed for a job waits, every node that keeps the key has to seal
    it anew: an older one could drop the only key that opens it (#785)."""
    if rt.demo:
        return []
    waiting = {d["id"] for kind in WAITING_KINDS for d in rt.store.list(kind)}
    if not waiting or not (old := _without(rt, RESEAL_FEATURE)):
        return []
    titles = [
        i18n.stored(job.title, job.i18n.get("title"))
        for job in rt.engine.list(open_only=True)
        if any(key in json.dumps([s.params for s in job.steps]) for key in waiting)
    ]
    if not titles:  # being prepared right now, or its job has just ended
        return [
            tr(
                "Update OpsTend on these nodes first, or remove them: {names}. An older version "
                "could lose what was just typed for a change. Try again in a few minutes.",
                names=old,
            )
        ]
    return [
        tr(
            "Update OpsTend on these nodes first, or remove them: {names}. An older version "
            "could lose what was typed for these jobs that wait: {jobs}. You can also approve "
            "or cancel the jobs under Jobs, then replace the key.",
            names=old,
            jobs=joined(titles),
        )
    ]


def waiting_for(rt: Runtime, kid: str) -> list[str]:
    """Which controllers still have to fetch the announced key before the switch."""
    if rt.demo:
        return []
    voters = set(rt.raft.voters)
    nodes = {n.id: n for n in rt.fleet().nodes()}
    me = rt.config.node.id
    holders = {me} | {i for i, n in nodes.items() if kid in n.data_keys}
    waiting = [
        nodes[i].name if i in nodes else i
        for i in voters - holders
        if i not in nodes or nodes[i].state == NodeState.HEALTHY
    ]
    if len(voters & holders) < len(voters) // 2 + 1:
        waiting = [nodes[i].name if i in nodes else i for i in voters - holders]
    return sorted(waiting)


def left_over(rt: Runtime, kid: str) -> list[dict[str, Any]]:
    """Secrets not sealed with `kid`."""
    return [d for d in sealed_here(rt.store) if d.get("sealed", {}).get("kid") != kid]


def overview(rt: Runtime) -> dict[str, Any]:
    state = rt.vault.state()
    coming = state.get("next")
    return {
        "id": rt.vault.key.id[:8],
        "secrets": len(sealed_here(rt.store)),
        "rotated_at": state.get("rotated_at"),
        "rotating": bool(coming),
        "waiting_for": waiting_for(rt, coming) if coming else [],
        # While it is being replaced, what waits for a job can still hold the switch.
        "blockers": waiting_blockers(rt) if coming else blockers(rt),
    }


async def _announce(rt: Runtime, by: str) -> str:
    state = rt.vault.state()
    key = DataKey.generate()
    rt.vault.add(key)  # on disk before anyone hears of it
    record = {
        "current": state.get("current") or rt.vault.key.id,
        "next": key.id,
        "rotated_at": state.get("rotated_at"),
        "by": by,
        "started_at": utcnow().isoformat(),
    }
    await rt.write({"op": "meta", "key": META, "value": json.dumps(record)})
    return key.id


async def start(rt: Runtime, by: str) -> None:
    if rt.vault.state().get("next"):
        raise RuntimeError(tr("The key is being replaced already."))
    if found := blockers(rt):
        raise RuntimeError(found[0])
    unreadable = []
    for doc in sealed_here(rt.store):
        try:
            rt.vault.open(doc["id"], doc["sealed"])
        except MissingKey:
            unreadable.append(doc["id"])
    if unreadable:
        raise RuntimeError(
            trn(
                "{count} stored secret cannot be read on this node, so the key stays.",
                "{count} stored secrets cannot be read on this node, so the key stays.",
                count=len(unreadable),
            )
        )
    await _announce(rt, by)


def _sealed_anew(rt: Runtime, docs: list[dict[str, Any]], kid: str) -> dict[str, Any]:
    key = rt.vault.ring[kid]
    changes = {}
    for doc in docs:
        try:
            value = rt.vault.open(doc["id"], doc["sealed"])
        except MissingKey:
            log.error("secret %s cannot be read and keeps its old seal", doc["id"])
            continue
        changes[doc["id"]] = {
            "from": doc["sealed"],
            "sealed": key.encrypt(value, f"secret:{doc['id']}"),
        }
    return changes


async def advance(rt: Runtime) -> None:
    """On the leader: take the next step, if one is due."""
    if rt.raft.role != Role.LEADER and not rt.demo:
        return
    state = rt.vault.state()
    if not state:
        return
    coming = state.get("next")
    if coming:
        if coming not in rt.vault.ring:
            await fetch(rt)
            if coming not in rt.vault.ring and not _held_somewhere(rt, coming):
                log.warning("nobody reachable holds the announced key; announcing another")
                await _announce(rt, str(state.get("by", "")))
            return
        if waiting_for(rt, coming) or waiting_blockers(rt):
            return
        record = {
            "current": coming,
            "next": None,
            "previous": state.get("current"),
            "rotated_at": utcnow().isoformat(),
            "by": state.get("by"),
        }
        changes = _sealed_anew(rt, left_over(rt, coming), coming)
        await rt.write({"op": "rekey", "secrets": changes, "meta": json.dumps(record)})
        rt.audit.record(str(state.get("by", "opstend")), "datakey.replaced", "cluster")
        log.info("the data key was replaced; %s secrets sealed anew", len(changes))
        return
    current = str(state["current"])
    if current in rt.vault.ring and (stragglers := left_over(rt, current)):
        if changes := _sealed_anew(rt, stragglers, current):
            await rt.write({"op": "rekey", "secrets": changes})
    if current in rt.vault.ring:
        await _seal_waiting_anew(rt, current)


async def _seal_waiting_anew(rt: Runtime, kid: str) -> None:
    """What was typed for jobs that wait. Written like any document, because an older
    version's `rekey` knows only secrets. It never changes, only goes with its job; if it
    goes in between, the clean-up of its kind clears what is written here."""
    for kind in WAITING_KINDS:
        old = [d for d in rt.store.list(kind) if d["sealed"].get("kid") != kid]
        for key, change in _sealed_anew(rt, old, kid).items():
            if doc := rt.store.get(kind, key):
                data = doc | {"sealed": change["sealed"]}
                await rt.write({"op": "put", "kind": kind, "id": key, "data": data})


def _held_somewhere(rt: Runtime, kid: str) -> bool:
    return any(kid in n.data_keys for n in rt.fleet().nodes() if n.state == NodeState.HEALTHY)


def wanted(rt: Runtime) -> list[str]:
    """Keys this node should have and does not."""
    state = rt.vault.state()
    named = {state.get("current"), state.get("next")} | keys_in_use(rt.store)
    return sorted(str(k) for k in named if k and k not in rt.vault.ring)


async def fetch(rt: Runtime) -> None:
    """On every node that keeps the data: get the keys it lacks, from the leader or
    another controller, sealed for this node's certificate.
    """
    missing = wanted(rt)
    if not missing or rt.identity is None:
        return
    me = rt.config.node.id
    peers = json.loads(rt.store.meta("peers") or "{}")
    asked = [rt.raft.leader_id, *rt.raft.voters]
    sources = [p for p in dict.fromkeys(asked) if p and p != me and p in peers]
    async with httpx.AsyncClient(verify=rt.identity.client_context(), timeout=10) as client:
        for kid in missing:
            for source in sources:
                sealing, kem_key = offer()
                try:
                    answer = await client.post(
                        f"{peers[source]}/cluster/certificate/data-key",
                        json={"kid": kid, "sealing": sealing},
                    )
                except httpx.HTTPError:
                    continue
                if answer.status_code != 200:
                    continue
                sealed = answer.json()["sealed"]
                key = DataKey(open_sealed(certificates.private_key(rt.identity), sealed, kem_key))
                if key.id != kid:
                    log.error("%s sent another key than asked for", source)
                    continue
                rt.vault.add(key)
                log.info("this node now holds a new data key")
                break


def tidy(rt: Runtime) -> None:
    """On every node: put the current key into `data.key` once it is here, and drop
    older ones once nothing in this node's own copy needs them.
    """
    state = rt.vault.state()
    current = state.get("current")
    if not current or current not in rt.vault.ring:
        return
    rt.vault.use(current)
    if state.get("next"):
        return
    needed = {current} | keys_in_use(rt.store)
    if None in needed:  # sealed before keys had names: any of them may be it
        return
    for kid in [k for k in rt.vault.ring if k not in needed]:
        rt.vault.forget(kid)
        log.info("an earlier data key is no longer needed and was removed")


async def follow(rt: Runtime) -> None:
    await fetch(rt)
    tidy(rt)
