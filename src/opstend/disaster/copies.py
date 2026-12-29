"""Keeping copies of OpsTend's state on the nodes.

The leader writes a new copy when something was decided since the last one, and at
least once a day. Every node, those at other sites too, fetches the newest one: it
cannot read it, and if one place is lost, a copy is somewhere else.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from opstend.cluster import webauthority
from opstend.cluster.consensus import Role
from opstend.cluster.enrollment import ClusterCA
from opstend.core.jobs import COMMANDS
from opstend.core.models import utcnow
from opstend.core.store import Store
from opstend.disaster import archive, auditlogs
from opstend.i18n import joined, tr
from opstend.workloads import locations, outside_damage

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.disaster")

KIT = "disaster.kit"  # meta: {"public": …, "created_at": …}
LATEST = "disaster.latest"  # meta: {"name": …, "created": …, "fingerprint": …, "kit": …}
# meta: {location id: {"state", "name", "snapshot" | "error", "at", "to"}}; before storage
# locations one flat value, read by `outside_copies` as the location it names
OUTSIDE = "disaster.outside"
KEEP = 7
SOONEST = timedelta(minutes=10)  # not more often than this, however much changes
LONGEST = timedelta(hours=24)
NAME = re.compile(r"opstend-state-\d{8}T\d{6}Z\.opr")


def outside_copies(store: Store) -> dict[str, dict[str, Any]]:
    """OpsTend's own copy in each storage location, by location id."""
    found = json.loads(store.meta(OUTSIDE) or "{}")
    if "state" in found:  # the one value from before storage locations
        place = locations.by_description(store, found.get("to"))
        return {place: found} if place else {}
    return {k: dict(v) for k, v in found.items() if isinstance(v, dict)}


def _meta(rt: Runtime, key: str) -> dict[str, Any]:
    return dict(json.loads(rt.store.meta(key) or "{}"))


def kit(rt: Runtime) -> dict[str, Any]:
    return _meta(rt, KIT)


def latest(rt: Runtime) -> dict[str, Any]:
    return _meta(rt, LATEST)


def folder(rt: Runtime) -> Path:
    return rt.data_dir / "recovery"


def local_names(rt: Runtime) -> list[str]:
    """The copies on this node, newest last."""
    if rt.demo:
        return sorted(rt.demo_copies)
    try:
        return sorted(p.name for p in folder(rt).iterdir() if NAME.fullmatch(p.name))
    except OSError:
        return []


def read(rt: Runtime, name: str) -> bytes:
    if rt.demo:
        return rt.demo_copies[name]
    if not NAME.fullmatch(name):
        raise FileNotFoundError(name)
    return (folder(rt) / name).read_bytes()


def keep(rt: Runtime, name: str, blob: bytes) -> None:
    if not NAME.fullmatch(name):
        raise ValueError(f"unexpected name {name!r}")
    if rt.demo:
        rt.demo_copies[name] = blob
        _simulate_outside(rt, name)
    else:
        target = folder(rt)
        target.mkdir(mode=0o700, exist_ok=True)
        part = target / f".{name}.part"
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        part.rename(target / name)  # never a half copy under a real name
    for old in local_names(rt)[:-KEEP]:
        if rt.demo:
            rt.demo_copies.pop(old, None)
        else:
            (folder(rt) / old).unlink(missing_ok=True)


def _simulate_outside(rt: Runtime, name: str) -> None:
    """The simulation's storage takes every copy at once."""
    now = utcnow().isoformat()
    held = {
        loc.id: {
            "state": "copied",
            "name": name,
            "to": locations.describe(loc),
            "at": now,
            "verified": {"at": now},
        }
        for loc, _ in locations.targets(rt.store)
    }
    rt.store.set_meta(OUTSIDE, json.dumps(held))


def _authority(rt: Runtime) -> tuple[bytes, bytes]:
    if rt.demo:
        ca = ClusterCA.create("demo")
        return ca.cert_pem, ca.key_pem()
    if rt.identity is None or not rt.identity.path("ca.key").exists():
        raise RuntimeError("this node does not hold the cluster's certificate authority yet")
    return rt.identity.path("ca.crt").read_bytes(), rt.identity.path("ca.key").read_bytes()


def due(rt: Runtime, now: datetime | None = None) -> bool:
    chosen = kit(rt)
    if not chosen:
        return False
    last = latest(rt)
    made_with = (last.get("kit"), last.get("history", 0), last.get("key")) if last else None
    if made_with != (chosen["public"], rt.raft.history, rt.vault.key.id):
        return True
    age = (now or datetime.now(UTC)) - datetime.fromisoformat(last["created"])
    if age >= LONGEST:
        return True
    return age >= SOONEST and last["fingerprint"] != archive.fingerprint(rt.store.dump())


async def make(rt: Runtime) -> dict[str, Any]:
    """On the leader: write a copy now and tell the others its name."""
    chosen = kit(rt)
    if not chosen:
        raise RuntimeError("create a recovery kit first")
    dump = rt.store.dump()
    dump["meta"].pop(LATEST, None)
    # The keys by which running jobs' commands can be stopped are no part of a copy.
    dump["docs"].pop(COMMANDS, None)
    certificate, ca_key = _authority(rt)
    logs = await auditlogs.collect(rt)
    found = archive.payload(
        dump,
        cluster=rt.config.cluster.name,
        version=rt.version,
        term=rt.raft.term,
        index=rt.raft.last_index,
        history=rt.raft.history,
        voters=list(rt.raft.voters),
        ca_certificate=certificate,
        ca_key=ca_key,
        web_ca_key=webauthority.own_key(rt),
        data_key=rt.vault.key.key,
        audit=logs,
        # Others still in use: announced, or a secret not yet sealed anew.
        more_keys=[k.key for kid, k in sorted(rt.vault.ring.items()) if kid != rt.vault.key.id],
    )
    blob = await asyncio.to_thread(archive.seal, found, chosen["public"])
    stamp = datetime.fromisoformat(found["created"]).strftime("%Y%m%dT%H%M%SZ")
    name = f"opstend-state-{stamp}.opr"
    keep(rt, name, blob)
    record = {
        "name": name,
        "created": found["created"],
        "bytes": len(blob),
        "kit": chosen["public"],
        # After a recovery or a new data key, a new copy is due at once.
        "history": rt.raft.history,
        "key": rt.vault.key.id,
        "fingerprint": archive.fingerprint(rt.store.dump()),
        "audit": auditlogs.summary(logs),
    }
    await rt.write({"op": "meta", "key": LATEST, "value": json.dumps(record)})
    return record


async def _ask_leader(rt: Runtime, path: str, timeout: float = 60) -> httpx.Response | None:
    leader = rt.raft.leader_id
    peers = json.loads(rt.store.meta("peers") or "{}")
    if rt.identity is None or not leader or leader == rt.config.node.id or leader not in peers:
        return None
    async with httpx.AsyncClient(
        verify=rt.identity.client_context(leader), timeout=timeout
    ) as client:
        return await client.post(f"{peers[leader]}{path}", json={})


async def make_anywhere(rt: Runtime) -> dict[str, Any]:
    """Save now, from whichever node a person is looking at: the leader writes the copy."""
    if rt.demo or rt.raft.role == Role.LEADER:
        return await make(rt)
    response = await _ask_leader(rt, "/cluster/recovery/make")
    if response is None or response.status_code != 200:
        raise RuntimeError(tr("The leading node could not save a copy just now. Try again."))
    record = dict(response.json())
    for _ in range(50):  # until this node knows of it, so that it can be downloaded here
        if latest(rt).get("name") == record["name"]:
            await fetch(rt)
            break
        await asyncio.sleep(0.1)
    return record


async def fetch(rt: Runtime) -> None:
    """On every node: get the newest copy from the leader, if it is not here yet."""
    wanted = latest(rt).get("name")
    if not wanted or wanted in local_names(rt):
        return
    response = await _ask_leader(rt, "/cluster/recovery/copy", timeout=120)
    if response is None:
        return
    if response.status_code != 200:
        log.warning("could not fetch the newest copy of the state: %s", response.status_code)
        return
    name = response.headers.get("x-opstend-name", "")
    archive.facts(response.content)  # only keep what is a copy
    keep(rt, name, response.content)


def _first_outside(store: Store, found: dict[str, dict[str, Any]]) -> dict[str, Any]:
    first = locations.chosen(store, None)
    if first is not None and first.id in found:
        return found[first.id]
    return next(iter(found.values()), {})


def _lacking(store: Store, places: set[str]) -> str:
    """Which applications have copies outside and none of them whole, in words; "" if each
    has one."""
    names = {d["id"]: str(d.get("name") or d["id"]) for d in store.list("workload")}
    found = outside_damage.lacking(store.list("backup"), places)
    gone = sorted(names[ident] for ident in found if ident in names)
    if not gone:
        return ""
    return tr("No complete copy outside the fleet of: {names}.", names=", ".join(gone))


def overview(rt: Runtime) -> dict[str, Any]:
    """What a person needs to know: is there a kit, and where are copies."""
    chosen, last = kit(rt), latest(rt)
    outside = outside_copies(rt.store)
    nodes = []
    for node in rt.store.list("node"):
        have = node.get("recovery_copy")
        # The simulation has no heartbeats: its healthy nodes have fetched the copy.
        if node["id"] == rt.config.node.id or (rt.demo and node.get("state") == "healthy"):
            names = local_names(rt)
            have = names[-1] if names else None
        nodes.append(
            {
                "id": node["id"],
                "name": node.get("name", node["id"]),
                "site": node.get("site", "default"),
                "external": node.get("labels", {}).get("external") == "yes",
                "copy": have,
                "current": bool(have) and have == last.get("name"),
            }
        )
    current = [n for n in nodes if n["current"]]
    age = datetime.now(UTC) - datetime.fromisoformat(last["created"]) if last else None
    gaps = last.get("audit") or {}
    named = {d["id"]: d.get("name", d["id"]) for d in rt.store.list("node")}
    places = len({n["site"] for n in current})
    storage = [loc for loc, _ in locations.targets(rt.store)]
    missing, checking = "", False
    if chosen and current:
        if storage:
            missing, checking = _readable_outside(storage, outside)
            if lacking := _lacking(rt.store, {loc.id for loc in storage}):
                missing, checking = joined([m for m in (missing, lacking) if m], " "), False
        elif places < 2:
            missing = tr(
                "All copies are at one place. Set up Storage so that one lies outside, or add "
                "a machine at another place."
            )
    return {
        # Whose audit log the newest copy lacks, or holds only the newest part of.
        "audit_missing": [named.get(n, n) for n in gaps.get("missing", [])],
        "audit_cut": [named.get(n, n) for n in gaps.get("cut", [])],
        # A copy is made at least daily; an older one means that saving does not work.
        "stale": bool(chosen) and (age is None or age > LONGEST + timedelta(hours=2)),
        "kit": {"created_at": chosen["created_at"]} if chosen else None,
        "latest": {k: last[k] for k in ("name", "created", "bytes")} if last else None,
        "nodes": nodes,
        "places_with_current_copy": places,
        "storage": bool(storage),
        # Off-site: copied along with the applications' backups (workloads.backup_ops);
        # `outside` is the first backup target's, as before storage locations.
        "outside": _first_outside(rt.store, outside) or None,
        "outside_copies": outside,
        # Ready: losing the machines, or a whole place, still leaves a copy that can be read.
        "ready": bool(chosen) and bool(current) and not missing,
        "missing": missing,
        "checking": checking,
    }


RETRY_OUTSIDE = timedelta(minutes=10)  # after a copy of the state that did not reach the storage
RETRY_OUTSIDE_MAX = timedelta(hours=2)  # the pause doubles with every try, up to this
# A copy of the state is made at least daily: one this old means that none arrives any more.
STATE_OLD = timedelta(days=3)


def unsent_outside(store: Store, location_id: str, now: datetime | None = None) -> str | None:
    """The name of the newest copy of OpsTend's state when it is not in the storage outside
    the fleet at `location_id` yet; None when it is there, or while the pause after a failed
    try lasts (ten minutes, doubling with every further try).
    """
    newest = json.loads(store.meta(LATEST) or "{}").get("name")
    if not newest:
        return None
    done = outside_copies(store).get(location_id, {})
    if done.get("state") == "copied":
        return None if done.get("name") == newest else str(newest)
    if at := done.get("at"):
        pause = RETRY_OUTSIDE * 2 ** min(int(done.get("tries", 1)) - 1, 10)
        if (now or utcnow()) - datetime.fromisoformat(at) < min(pause, RETRY_OUTSIDE_MAX):
            return None
    return str(newest)


def _readable_outside(places: list[Any], outside: dict[str, dict[str, Any]]) -> tuple[str, bool]:
    """What keeps OpsTend's state from being read back out of the storage (empty when a copy
    there is readable), and whether that copy still waits to be read back the first time."""
    why, checking = "", None
    for loc in places:
        held = outside.get(loc.id) or {}
        failed = held.get("verify_failed") or {}
        passed = str((held.get("verified") or {}).get("at") or "")
        at = held.get("at")
        if held.get("state") == "failed":
            problem = tr(
                "OpsTend's own copy did not reach {place}: {error}",
                place=loc.name,
                error=str(held.get("error", ""))[:300] or "-",
            )
        elif held.get("state") != "copied":
            continue
        elif held.get("damage") in outside_damage.BROKEN:
            problem = tr(
                "The storage {place} is damaged: the copy of OpsTend's state there may not "
                "read back.",
                place=loc.name,
            )
        elif failed and str(failed.get("at", "")) > passed:
            problem = tr(
                "The copy of OpsTend's state in {place} did not pass its check: {error}",
                place=loc.name,
                error=str(failed.get("error", ""))[:300] or "-",
            )
        elif at and utcnow() - datetime.fromisoformat(at) > STATE_OLD:
            problem = tr(
                "The newest copy of OpsTend's state in {place} is from {when:%Y-%m-%d %H:%M}. "
                "Nothing newer arrived there since.",
                place=loc.name,
                when=datetime.fromisoformat(at),
            )
        else:
            checking = not passed if checking is None else checking and not passed
            continue
        why = why or problem
    if checking is not None:
        return "", checking
    return why or tr(
        "OpsTend's own copy is not in your storage yet. It is sent there within a few minutes."
    ), False


RESTORED = "disaster.restored"  # meta: {"copy": when the copy was made, "at": restore time, "as"}
NOTICE_DAYS = 14  # how long a restored OpsTend keeps saying what the copy could not hold


def restored_notice(store: Store, now: datetime | None = None) -> list[dict[str, Any]]:
    """For two weeks after a restore from a copy: what was decided after the copy is gone,
    so what was revoked since may work again. An insight, not an incident: nothing is
    broken, but a person has to look once."""
    found = json.loads(store.meta(RESTORED) or "{}")
    if not found.get("at"):
        return []
    at = datetime.fromisoformat(found["at"])
    if (now or utcnow()) - at > timedelta(days=NOTICE_DAYS):
        return []
    made = datetime.fromisoformat(found["copy"]).strftime("%Y-%m-%d %H:%M UTC")
    broken = (
        [
            {
                "id": "restored-audit-log",
                "target": "cluster",
                "workload": None,
                "severity": "medium",
                "title": tr("A restored audit log does not check out"),
                "detail": tr(
                    "The chain of the audit log of {nodes} does not hold. It was restored as it "
                    "is; do not rely on it as proof.",
                    nodes=", ".join(found["audit_broken"]),
                ),
                "at": found["at"],
            }
        ]
        if found.get("audit_broken")
        else []
    )
    return [
        *broken,
        {
            "id": "restored-from-copy",
            "target": "cluster",
            "workload": None,
            "severity": "medium",
            "title": tr("OpsTend was restored from a copy of {made}", made=made),
            "detail": tr(
                "What was decided after that time is gone: an API token, account, "
                "second factor or machine that was revoked or removed since may work or "
                "be listed again, and tokens, accounts and settings made since are missing. "
                "Look at Accounts, API tokens and Cluster and roles, and remove again what "
                "should stay gone."
            ),
            "at": found["at"],
        },
    ]
