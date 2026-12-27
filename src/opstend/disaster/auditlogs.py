"""The audit logs of the controllers in the copy of OpsTend's state (#586).

Each controller has a log of its own, with its own chain of hashes. The leader takes all of
them into the copy, each compressed on its own as it arrives. A log that cannot be had is
named there and keeps no copy from being made. A restore gives the controller that is
restored its own log back and files those of the others beside it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx

from opstend.core.audit import AuditLog, chain_holds, read_export
from opstend.core.store import Store
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.disaster")

FILE = "audit.db"
CUT = "x-opstend-audit-cut"  # a node's answer: older entries did not fit
OTHERS = "audit-restored"  # the logs of the other controllers, after a restore
# Uncompressed, of each log: the copy is kept seven times on every node.
LIMIT = 50 * 1024 * 1024
TIMEOUT = 60.0
# A log this large, or one a disk has little room beside, is worth a word.
LARGE = 500 * 1024 * 1024
SMALL = 50 * 1024 * 1024
ROOM = 2 * 1024**3


def controllers(rt: Runtime) -> list[str]:
    """The other nodes that keep a log worth saving."""
    return sorted({*rt.raft.voters, *rt.raft.learners} - {rt.config.node.id})


async def ask(rt: Runtime, node_id: str, size_only: bool = False) -> httpx.Response:
    peers = json.loads(rt.store.meta("peers") or "{}")
    if rt.identity is None or node_id not in peers:
        raise ConnectionError(f"{node_id} is not known")
    async with httpx.AsyncClient(
        verify=rt.identity.client_context(node_id), timeout=TIMEOUT
    ) as client:
        return await client.post(f"{peers[node_id]}/cluster/audit", json={"size_only": size_only})


async def collect(rt: Runtime) -> dict[str, Any]:
    """On the leader: {"logs": {node: {"gz", "cut"}}, "missing": {node: why}}."""
    logs: dict[str, Any] = {}
    missing: dict[str, str] = {}

    def take(node_id: str, packed: bytes, cut: bool) -> None:
        logs[node_id] = {"gz": base64.b64encode(packed).decode(), "cut": cut}

    try:
        # Off the loop: a large log takes seconds, and the leader must go on leading.
        take(rt.config.node.id, *await asyncio.to_thread(rt.audit.export_cut, LIMIT))
    except (sqlite3.Error, OSError, ValueError):
        log.warning("the audit log of this node did not go into the copy", exc_info=True)
        missing[rt.config.node.id] = "unreadable"
    for node_id in [] if rt.demo else controllers(rt):
        try:
            answer = await ask(rt, node_id)
            if answer.status_code != 200:
                missing[node_id] = "older version" if answer.status_code == 404 else "refused"
                continue
            said = answer.headers.get(CUT)
            first = next(read_export(answer.content), None)
            # A node that does not say has never moved entries out: its numbers tell.
            take(node_id, answer.content, said == "1" if said else bool(first and first[0] > 1))
        except (httpx.HTTPError, OSError, ValueError, EOFError):
            missing[node_id] = "unreachable"
    return {"logs": logs, "missing": missing}


def summary(found: dict[str, Any]) -> dict[str, list[str]]:
    return {
        "missing": sorted(found["missing"]),
        "cut": sorted(n for n, entry in found["logs"].items() if entry.get("cut")),
    }


def status(rt: Runtime) -> dict[str, int]:
    """How large this node's log is, and what its disk still takes."""
    data = Path(rt.config.data_dir).absolute()
    disk = next(p for p in (data, *data.parents) if p.exists())
    return {
        "bytes": rt.audit.size(),
        "free": shutil.disk_usage(disk).free,
        "finished_year": rt.audit.finished_year() or 0,
    }


def worrying(found: dict[str, int]) -> bool:
    size, free = found["bytes"], found["free"]
    return size > LARGE or (size > SMALL and free < max(ROOM, 4 * size))


LARGE_LOGS = "audit.large"  # store meta: {node id: `status`} of the logs worth a word
WATCH_EVERY = 3600.0


async def watch(rt: Runtime) -> None:
    """On the leader: which controllers' logs are worth a word. Written only when that
    changes; a controller that cannot be asked keeps what was last said of it."""
    if rt.demo:
        return
    before = json.loads(rt.store.meta(LARGE_LOGS) or "{}")
    found: dict[str, dict[str, int]] = {}
    for node_id in [rt.config.node.id, *controllers(rt)]:
        try:
            if node_id == rt.config.node.id:
                said = status(rt)
            else:
                answer = await ask(rt, node_id, size_only=True)
                answer.raise_for_status()
                said = dict(answer.json())
            if worrying(said):
                found[node_id] = said
        except (httpx.HTTPError, OSError, ValueError, KeyError, sqlite3.Error):
            if node_id in before:
                found[node_id] = before[node_id]
    if set(found) != set(before):
        await rt.write({"op": "meta", "key": LARGE_LOGS, "value": json.dumps(found)})


def notice(store: Store) -> list[dict[str, Any]]:
    """A quiet word before an audit log endangers its disk. Nothing is deleted."""
    return [
        {
            "id": f"audit-log-large:{node_id}",
            "target": f"node/{node_id}",
            "workload": None,
            "severity": "medium",
            "title": tr("The audit log on {name} is getting large", name=node.get("name", node_id)),
            "detail": tr(
                "It takes {size} MB, and its disk has {free} GB free. OpsTend removes "
                "entries only when you let it move finished years to a storage location "
                "(Settings, OpsTend backup). Or give this machine more disk space.",
                size=said["bytes"] // 1024**2,
                free=said["free"] // 1024**3,
            ),
        }
        for node_id, said in sorted(json.loads(store.meta(LARGE_LOGS) or "{}").items())
        if (node := store.get("node", node_id))
    ]


def _write(path: Path, packed: bytes) -> AuditLog:
    path.unlink(missing_ok=True)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    audit = AuditLog(path)
    audit.load(read_export(packed))
    return audit


def in_words(done: dict[str, Any]) -> list[str]:
    """What a restore says about the audit logs, on the command line."""
    said = [
        ("broken", "The chain of the audit log does not hold, or it could not be written"),
        ("missing", "The copy has no audit log"),
        ("cut", "The copy holds only the newest part of the audit log"),
    ]
    return [f"{text} for: {', '.join(done[key])}." for key, text in said if done.get(key)]


def set_aside(data_dir: Path) -> None:
    """Keep a log that a restored one is about to take the place of."""
    here = data_dir / FILE
    if here.exists():
        kept = data_dir / f"audit-before-restore-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
        here.rename(kept)
        kept.chmod(0o600)


def restore(data_dir: Path, found: dict[str, Any], me: str) -> dict[str, Any]:
    """Write the logs of a copy. A chain that does not hold is restored as it is and
    named: nothing is left out, and nothing stops the restore."""
    broken: list[str] = []
    end: dict[str, Any] = {}
    for node_id, entry in sorted(found.get("logs", {}).items()):
        name = node_id.replace("/", "_").replace("..", "_")
        try:
            packed = base64.b64decode(entry["gz"])
            if not chain_holds(read_export(packed)):
                broken.append(node_id)
            if node_id == me:
                set_aside(data_dir)
                audit = _write(data_dir / FILE, packed)
                seq, digest = audit.head()
                end = {"seq": seq, "hash": digest}
            else:
                folder = data_dir / OTHERS
                folder.mkdir(mode=0o700, exist_ok=True)
                audit = _write(folder / f"{name}.db", packed)
            audit.close()
        except (ValueError, KeyError, OSError, EOFError, sqlite3.Error, TypeError):
            log.warning("an audit log in the copy could not be written", exc_info=True)
            broken.append(node_id)
    return {
        "broken": sorted(set(broken)),
        "missing": sorted(found.get("missing", {})),
        "cut": summary({"logs": found.get("logs", {}), "missing": {}})["cut"],
        "chain_ended_at": end,
    }
