"""Starting again after a disaster. Both ways run as root with the service stopped.

**Restore** builds a controller on a new machine from a copy of the state. It takes the
name of one of the lost controllers, so that machines that survived recognise it. First it
makes sure that no other machine is that controller (see guard).

**Quorum** carries on with one surviving voter when the others are gone for good.

Either way a new **history** starts (see consensus): every message carries it, so a
forgotten voter that comes back, or several of them that are still a majority among
themselves, cannot lead the recovered cluster, and takes over its state as a whole.
Term and log position also jump far ahead, for nodes that run an older OpsTend.
"""

from __future__ import annotations

import base64
import json
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opstend.cluster import addresses, own_address, webauthority
from opstend.cluster.consensus import RaftStorage
from opstend.cluster.enrollment import ClusterCA, key_pem, make_csr, new_key
from opstend.cluster.node import Identity
from opstend.core.audit import AuditLog
from opstend.core.jobs import Job, JobState
from opstend.core.store import Store
from opstend.disaster import auditlogs, copies, guard
from opstend.i18n import tr
from opstend.secrets import DataKey, MissingKey, Vault, sealed_here
from opstend.setup import NODE_FILE, NODE_NAME

TERM_JUMP = 1_000_000
INDEX_JUMP = 1_000_000_000
LOST = "lost"  # a label: not heard of since a recovery; counts for nothing until it is back


class RebuildError(RuntimeError):
    pass


def _end_jobs(store: Store, *, from_copy: bool) -> tuple[int, int]:
    """What was running when this history ends did not finish as far as anybody knows.
    A job still waiting for its time stays - unless the state comes from a copy: it may
    have run since the copy was made, so it must not run again by itself.
    Returns how many were marked failed and how many were cancelled.
    """
    ends: dict[str, JobState] = {s: JobState.FAILED for s in (JobState.RUNNING, JobState.VERIFYING)}
    if from_copy:
        ends[JobState.SCHEDULED] = JobState.CANCELLED
    done = {JobState.FAILED: 0, JobState.CANCELLED: 0}
    for job in store.list("job"):
        end = ends.get(str(job.get("state")))
        if end is None:
            continue
        ended = Job.model_validate(job)
        ended.state = end
        ended.message = (
            tr("Interrupted by a recovery of the cluster. Check the system.")
            if end == JobState.FAILED
            else tr("Cancelled by a restore from a copy: it may have run since. Plan it again.")
        )
        ended.remember_texts("message")
        store.put("job", ended.id, ended)
        done[end] += 1
    return done[JobState.FAILED], done[JobState.CANCELLED]


def _set_lost(store: Store, node_ids: set[str]) -> None:
    for node in store.list("node"):
        if node["id"] in node_ids:
            node["state"] = "down"
            node["voter"] = False
            node["labels"] = {**node.get("labels", {}), LOST: "yes"}
            store.put("node", node["id"], node)


def _new_history(
    raft: RaftStorage, store: Store, me: str, term: int, index: int, before: int
) -> int:
    # The time of the recovery: of two recoveries, the later one counts.
    history = max(before + 1, int(time.time()))
    raft.save_history(history, history)
    store.set_meta("placement", "{}")  # planned again from who is really there
    new_index, new_term = index + INDEX_JUMP, term + TERM_JUMP
    raft.clear_log()
    raft.compact(
        new_index, {"index": new_index, "term": new_term, "voters": [me], "data": store.dump()}
    )
    raft.save_state(new_term, None)
    return history


def _unused(data_dir: Path) -> bool:
    """A fresh installation: it made a cluster of its own when it started, but nobody has
    set it up - no account, no other node.
    """
    store = state_of(data_dir)[0]
    return not store.list("user") and len(store.list("node")) <= 1


def _forget(data_dir: Path) -> None:
    """Remove the empty cluster of an unused installation."""
    shutil.rmtree(data_dir / "cluster")
    for name in ("state.db", "raft.db", "setup-code", "sessions.db"):
        for suffix in ("", "-wal", "-shm"):
            (data_dir / f"{name}{suffix}").unlink(missing_ok=True)


def restore(
    data_dir: Path,
    payload: dict[str, Any],
    *,
    address: str,
    cluster_port: int,
    take_over: str = "",
    network: guard.Network | None = None,
) -> dict[str, Any]:
    """Write a controller's identity and state into a fresh or unused data directory.

    Refused while another machine is that controller, or became it after the copy was
    made (see guard); `network` stands in for the real one in tests.
    """
    identity = Identity(data_dir)
    if identity.exists and not _unused(data_dir):
        raise RebuildError(
            "this machine is already in use; restore onto a fresh installation that "
            "nobody has set up"
        )
    docs = payload["state"]["docs"]
    nodes = docs.get("node", {})
    voters = [v for v in payload["voters"] if v in nodes]
    me = f"node-{take_over}" if take_over and not take_over.startswith("node-") else take_over
    me = me or (voters[0] if voters else "")
    if me not in nodes:
        raise RebuildError(
            f"there was no node {me!r}; take the name of one of: {', '.join(sorted(nodes))}"
        )
    name = me.removeprefix("node-")
    if not NODE_NAME.fullmatch(name):
        raise RebuildError(f"{name!r} cannot be used as a node name")

    ca = ClusterCA(payload["ca_certificate"].encode(), payload["ca_key"].encode())
    ca.check_pair()
    key = new_key()
    cert = ca.sign(make_csr(key, me, [address]))
    here = guard.machine()
    try:
        network = network or guard.ClusterNetwork(ca.cert_pem, cert, key_pem(key))
        checked = guard.check(payload, me, network, here, address)
    except guard.Refused as exc:
        raise RebuildError(*exc.args) from None
    if identity.exists:  # only now: the copy is usable and nobody else is this controller
        _forget(data_dir)
    store = Store(data_dir / "state.db")
    store.restore(payload["state"])
    identity.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity._write("ca.crt", ca.cert_pem)
    identity._write("ca.key", ca.key_pem(), secret=True)
    if web := payload.get("web_ca_key"):
        identity._write(webauthority.KEY, web.encode(), secret=True)
    identity._write("node.key", key_pem(key), secret=True)
    DataKey(base64.b64decode(payload["data_key"])).save(identity.path("data.key"))
    for text in payload.get("more_keys", []):
        more = DataKey(base64.b64decode(text))
        more.save(identity.path("keys") / more.id)
    logs = auditlogs.restore(data_dir, payload.get("audit") or {}, me)
    record = AuditLog(data_dir / auditlogs.FILE)
    record.record(
        "opstend",
        "cluster.restore",
        f"node/{me}",
        outcome="failed" if logs["broken"] else "ok",
        detail={"copy": payload["created"], **logs},
    )
    record.close()
    mine = f"https://{address}:{cluster_port}"
    peers = {**json.loads(store.meta("peers") or "{}"), me: mine}
    store.set_meta("peers", json.dumps(peers))
    # Where it was followed to before (#923) was another machine's address.
    for entry, value in addresses.forgotten(store, me).items():
        store.set_meta(entry, value)
    (data_dir / own_address.WRITTEN).unlink(missing_ok=True)
    # So that a second restore as this controller, from an older copy, sees this one.
    store.set_meta(guard.ARRIVALS, guard.arrival(store, me, "restored", address))
    # What the restored fleet must tell its people: everything decided after this copy is gone.
    store.set_meta(
        copies.RESTORED,
        json.dumps(
            {
                "copy": payload["created"],
                "at": datetime.now(UTC).isoformat(),
                "as": me,
                "audit_broken": logs["broken"],
            }
        ),
    )
    identity._save_membership([me], {}, founder=True)

    node = store.get("node", me) or {}
    old = str(node.get("address") or "")
    labels = {k: v for k, v in node.get("labels", {}).items()
              if k not in ("external", "trust", "voter", LOST)}  # fmt: skip
    node.update(address=address, labels=labels, voter=True, state="healthy", host_id=None)
    store.put("node", me, node)
    held = [str(n.get("address") or "") for n in store.list("node")]
    for doc in addresses.repointed(store.list(addresses.PUSH), {old: address}, held):
        store.put(addresses.PUSH, doc["id"], doc)
    _set_lost(store, set(nodes) - {me})
    interrupted, cancelled = _end_jobs(store, from_copy=True)
    _new_history(
        RaftStorage(data_dir / "raft.db"),
        store,
        me,
        int(payload["term"]),
        int(payload["index"]),
        int(payload.get("history", 0)),
    )
    (data_dir / NODE_FILE).write_text(json.dumps({"name": name}))
    # Written last: it marks the identity as complete.
    identity._write("node.crt", cert)
    return {
        "node": name,
        "checked": checked.note(),
        "others": sorted(set(nodes) - {me}),
        "interrupted_jobs": interrupted,
        "cancelled_jobs": cancelled,
        "audit": logs,
    }


def state_of(data_dir: Path) -> tuple[Store, RaftStorage, int, int, list[str]]:
    """The state this node would come to as leader: its snapshot and everything in its log."""
    raft = RaftStorage(data_dir / "raft.db")
    term, _, entries, snapshot = raft.load()
    voters = list(snapshot.get("voters") or [])
    store = Store(data_dir / "state.db")
    if snapshot.get("data") is not None:
        store.restore(snapshot["data"])
    index = int(snapshot.get("index", 0))
    for position, entry in entries:
        op = entry.command.get("op")
        if op == "voters":
            voters = list(entry.command["voters"])
        elif op != "noop":
            store.apply(entry.command)
        index = max(index, position)
    return store, raft, term, index, voters


def _without_key(data_dir: Path, store: Store) -> int:
    """How many stored secrets no key on this node opens."""
    vault = Vault(
        store,
        DataKey(Identity(data_dir).path("data.key").read_bytes()),
        Identity(data_dir).path("data.key"),
    )
    count = 0
    for doc in sealed_here(store):
        try:
            vault.open(doc["id"], doc["sealed"])
        except MissingKey:
            count += 1
    return count


def recover_quorum(data_dir: Path, me: str) -> dict[str, Any]:
    """Make this surviving voter the only one. The others rejoin by themselves if they
    ever come back; until then they count for nothing.
    """
    identity = Identity(data_dir)
    if not identity.exists or not identity.path("data.key").exists():
        raise RebuildError("this machine holds no copy of the cluster's data")
    store, raft, term, index, voters = state_of(data_dir)
    voters = voters or list(identity.membership().get("voters") or [])
    if me not in voters:
        raise RebuildError("only a voter can carry on alone; run this on one of: "
                           + ", ".join(sorted(voters)))  # fmt: skip
    if store.get("node", me) is None:
        raise RebuildError("this node does not know itself; use a copy of the state instead")
    if unreadable := _without_key(data_dir, store):
        raise RebuildError(
            f"this node does not hold the key for {unreadable} stored secrets (the data "
            "key was being replaced); run this on another controller, or restore a copy"
        )
    gone = set(voters) - {me}
    _set_lost(store, gone)
    interrupted, _ = _end_jobs(store, from_copy=False)
    _new_history(raft, store, me, term, index, max(raft.histories()))
    identity._save_membership([me], {}, founder=bool(identity.membership().get("founder")))
    return {
        "node": me,
        "given_up": sorted(gone),
        "can_add_nodes": identity.path("ca.key").exists(),
        "interrupted_jobs": interrupted,
    }
