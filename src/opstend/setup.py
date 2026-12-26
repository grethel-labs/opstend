"""First start of a node: a setup code, and joining an existing OpsTend from the web app.

A fresh installation can be claimed by whoever reaches it first, so everything that
turns it into "someone's" OpsTend needs the setup code. The installer prints it as
part of the link; ``sudo opstend setup-code`` shows it again.

Joining from the web app happens in two steps. First the node enrolls into the
other cluster while it keeps running, into a staging directory, so a wrong code or
an unreachable cluster changes nothing. Then it restarts, and before anything is
opened the staged identity replaces its own one-node cluster.

Restoring a copy of the state from the web app (`disaster.outside`) stages the same
way, with the restored databases next to the identity; they replace the one-node
cluster's at the next start too.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
import secrets
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opstend.disaster import auditlogs

if TYPE_CHECKING:
    from opstend.config import Config

log = logging.getLogger("opstend.setup")

CODE_FILE = "setup-code"
NODE_FILE = "node.json"
STAGING = "join-staging"
READY = "ready"  # written last into the staging directory
ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"  # no 0/O, 1/I/L, U


def new_code() -> str:
    groups = ["".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3)]
    return "-".join(groups)


def normalize(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


def ensure_code(data_dir: Path) -> str:
    """The node's setup code, created on first use (readable by the service and root)."""
    path = data_dir / CODE_FILE
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        code = new_code()
        path.touch(mode=0o600)
        path.write_text(code + "\n")
        return code


def matches(data_dir: Path, given: str) -> bool:
    try:
        expected = (data_dir / CODE_FILE).read_text()
    except FileNotFoundError:
        return False
    return hmac.compare_digest(normalize(expected).encode(), normalize(given).encode())


def consume(data_dir: Path) -> None:
    (data_dir / CODE_FILE).unlink(missing_ok=True)


async def stage_join(data_dir: Path, token: str, node_id: str, info: dict[str, Any]) -> None:
    """Enroll into the other cluster without touching this node's current state."""
    from opstend.cluster.node import Identity

    staging = data_dir / STAGING
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o700, parents=True)
    try:
        await Identity(staging).join(token, node_id, info)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def mark_ready(data_dir: Path) -> None:
    """The staged identity is complete: the next start switches to it."""
    (data_dir / STAGING / READY).touch()


NODE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")


def choose_node_name(data_dir: Path, name: str) -> None:
    """Join under another name than the host name (kept with the staged identity)."""
    if not NODE_NAME.fullmatch(name):
        raise ValueError("names use letters, digits and '-'")
    (data_dir / STAGING / NODE_FILE).write_text(json.dumps({"name": name}))


def apply_node_name(data_dir: Path, config: Config) -> None:
    try:
        name = str(json.loads((data_dir / NODE_FILE).read_text())["name"])
    except (OSError, ValueError, KeyError):
        return
    if NODE_NAME.fullmatch(name):
        config.node.id, config.node.name = f"node-{name}", name


def apply_pending_join(data_dir: Path) -> bool:
    """At start-up, before any database is opened: switch to the staged cluster, and to
    its state if a restore staged that too."""
    staging = data_dir / STAGING
    if not (staging / READY).exists():
        shutil.rmtree(staging, ignore_errors=True)  # an interrupted attempt
        return False
    previous = data_dir / "cluster.before-join"
    shutil.rmtree(previous, ignore_errors=True)
    if (data_dir / "cluster").exists():
        (data_dir / "cluster").rename(previous)
    (staging / "cluster").rename(data_dir / "cluster")
    # The state of the one-node cluster; the new cluster sends its own, or a restore
    # staged it. The audit log stays, unless a restore brings the one of the copy.
    if (staging / auditlogs.FILE).exists():
        auditlogs.set_aside(data_dir)
        (staging / auditlogs.FILE).rename(data_dir / auditlogs.FILE)
    if (staging / auditlogs.OTHERS).exists():
        shutil.rmtree(data_dir / auditlogs.OTHERS, ignore_errors=True)
        (staging / auditlogs.OTHERS).rename(data_dir / auditlogs.OTHERS)
    for name in ("state.db", "raft.db"):
        staged = (staging / name).exists()
        for suffix in ("", "-wal", "-shm"):
            (data_dir / f"{name}{suffix}").unlink(missing_ok=True)
            if staged and (staging / f"{name}{suffix}").exists():
                (staging / f"{name}{suffix}").rename(data_dir / f"{name}{suffix}")
    # Sessions of the cluster left behind: its account names may repeat in the new one.
    (data_dir / "sessions.db").unlink(missing_ok=True)  # auth.SESSIONS_FILE
    (data_dir / NODE_FILE).unlink(missing_ok=True)
    if (staging / NODE_FILE).exists():
        (staging / NODE_FILE).rename(data_dir / NODE_FILE)
    shutil.rmtree(staging)
    shutil.rmtree(previous, ignore_errors=True)
    consume(data_dir)
    log.info("switched to the staged cluster")
    return True
