"""At boot, before `podman-restart.service` starts the containers (`ExecCondition`, see
`service/systemd/podman-restart.service.d`): `opstend boot-start`, as root.

It loads the workload firewall, so that no port listens without its rules (#946). In a
fleet it then asks the leader which applications of this computer now run elsewhere
(#979). Only where there are some does it have `opstend-boot-containers.service` start
the others (`opstend boot-containers`) and say so with `SKIP`; in every other case —
nothing moved, a single computer, nobody answers, any failure — the distribution's own
command runs unchanged. Nothing is ever removed here: that stays with the fence
(`workloads.fence`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import sqlite3
import subprocess
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any

SKIP = 77  # the unit's condition: do not run the distribution's command
# Waiting for a leader. After a power cut all computers start at once and none leads yet:
# this is what each of them loses then.
DEADLINE = 6.0
PATH = "/cluster/boot-question"
# What was not started, for the fence to start again should it belong here after all.
WITHHELD = Path("/run/opstend-boot/withheld.json")
UNIT = "podman-restart.service"
# Starts the rest where UNIT is skipped, and stops it at shutdown: what a unit starts
# stays its own, and a skipped one would neither keep nor stop it.
OURS = "opstend-boot-containers.service"
TO_START = Path("/run/opstend-boot/start.json")
# There from a boot at which the rules could not be loaded first: the node says so.
RULES_FAILED = Path("/run/opstend-boot/rules-failed")

Run = Callable[[list[str]], tuple[int, str]]
Post = Callable[[str], Awaitable[dict[str, Any]]]


def distro_filters(shown: str) -> list[str] | None:
    """The filters of the distribution's `ExecStart`, which differ between versions of
    Podman. None for anything but `podman start --all` with filters: then this computer
    starts its containers by its own command, unchanged."""
    commands = re.findall(r"argv\[\]=(.*?) ; ", shown)
    if len(commands) != 1:
        return None
    words = shlex.split(commands[0])
    if not words or Path(words[0]).name != "podman" or "start" not in words:
        return None
    rest = words[words.index("start") + 1 :]
    filters: list[str] = []
    every = False
    while rest:
        word = rest.pop(0)
        if word == "--all":
            every = True
        elif word == "--filter" and rest:
            filters += ["--filter", rest.pop(0)]
        elif word.startswith("--filter="):
            filters += ["--filter", word.removeprefix("--filter=")]
        else:
            return None
    return filters if every and filters else None


def to_start(run: Run, filters: list[str], withheld: list[str]) -> list[str] | None:
    """What the distribution would start, without the containers of `withheld`. None
    where none of those is among them or Podman cannot say: it then starts all."""
    listing = ["podman", "ps", "--all", "--quiet", "--no-trunc"]
    code, out = run([*listing, *filters])
    if code != 0:
        return None
    wanted = out.split()
    left: set[str] = set()
    for application in withheld:
        code, out = run([*listing, "--filter", f"label=opstend.workload={application}"])
        if code != 0:
            return None
        left.update(out.split())
    if not left.intersection(wanted):
        return None
    return [container for container in wanted if container not in left]


def moved_from(store: Any, node_id: str) -> list[str]:
    """The leader's answer: applications whose containers on the machine of node
    `node_id` (the one its certificate names) must not start, as they live elsewhere:
    moved away with the old copy not yet removed, or left there by a move that was cut
    off before the machine had proven itself (`workloads.comeback`)."""
    from opstend.workloads import comeback

    host = (store.get("node", node_id) or {}).get("host_id")
    if not host:
        return []
    unproven = {
        mark["id"]
        for kind in (comeback.KIND, comeback.LEFT)
        for mark in store.list(kind)
        if mark.get("other") == host
        and mark.get("host_id") != host
        and mark.get("phase") != comeback.Phase.STARTED
    }
    return sorted(
        doc["id"]
        for doc in store.list("workload")
        if doc.get("host_id") != host
        and (host in doc.get("abandoned_on", []) or doc["id"] in unproven)
    )


def others(store: Any, peers: dict[str, str], node_id: str) -> dict[str, str]:
    """Whom to ask, address and node: the other voters. A node without a vote is never
    believed."""
    return {
        peers[node["id"]]: node["id"]
        for node in store.list("node")
        if node.get("voter") and node["id"] != node_id and node["id"] in peers
    }


async def question(client: Any, url: str, node_id: str) -> dict[str, Any]:
    """Ask `url`, and take the answer only if the certificate there names `node_id`:
    every node has one of the cluster's authority, and one of them could sit at a
    controller's address."""
    from opstend.cluster.peers import peer_from_der

    async with client.stream("POST", url + PATH, json={}) as response:
        tls = response.extensions["network_stream"].get_extra_info("ssl_object")
        found = peer_from_der(tls.getpeercert(binary_form=True)).node_id
        if found != node_id:
            raise PermissionError(f"{found} answered in place of {node_id}")
        response.raise_for_status()
        return dict(json.loads(await response.aread()))


async def ask(
    post: Post, urls: list[str], *, deadline: float = DEADLINE, pause: float = 0.5
) -> list[str] | None:
    """What the leader says moved away, None if no leader answered in time."""

    async def one(url: str) -> list[str] | None:
        said = False
        while True:
            try:
                answer = await post(url)
                if answer.get("leader") is True:
                    return [str(a) for a in answer.get("apps", [])]
            except Exception as exc:  # still starting, or not there: ask again
                if not said:  # once, not twice a second
                    print(f"{url}: {type(exc).__name__} {exc}")
                said = True
            await asyncio.sleep(pause)

    asking = [asyncio.ensure_future(one(url)) for url in urls]
    try:
        async with asyncio.timeout(deadline):
            for first in asyncio.as_completed(asking):
                return await first
    except TimeoutError:
        return None
    finally:
        for task in asking:
            task.cancel()
    return None


class _Saved:
    """The stored documents, read without opening the database for writing: the service
    that owns it is not running yet."""

    def __init__(self, path: Path) -> None:
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)

    def list(self, kind: str) -> list[dict[str, Any]]:
        rows = self.db.execute("SELECT data FROM docs WHERE kind=?", (kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]

    def meta(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None


async def moved(config_path: str) -> list[str]:
    """The fleet's answer for this computer, [] where there is nobody to ask or none."""
    import httpx

    from opstend.cluster.node import Identity
    from opstend.cluster.peers import is_revoked
    from opstend.config import Config

    config = Config.load(config_path)
    identity = Identity(Path(config.data_dir), config.cluster.post_quantum == "required")
    if not identity.exists:
        return []
    saved = _Saved(Path(config.data_dir) / "state.db")
    urls = others(saved, json.loads(saved.meta("peers") or "{}"), config.node.id)
    if not urls:
        return []
    identity.revoked = partial(is_revoked, saved)

    async def post(url: str) -> dict[str, Any]:
        context = identity.client_context(urls[url])
        async with httpx.AsyncClient(verify=context, timeout=3) as client:
            return await question(client, url, urls[url])

    return await ask(post, list(urls)) or []


def _run(argv: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc)
    return done.returncode, done.stdout if done.returncode == 0 else done.stderr


def _leave(path: Path, text: str) -> None:
    """A file for the service, which runs as another user."""
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    path.parent.chmod(0o755)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o644)


def boot_start(config_path: str) -> int:
    """`opstend boot-start`. 0: the distribution's command runs. `SKIP`: everything that
    may start has been started here."""
    if os.geteuid() != 0:
        print("must run as root")
        return 1
    from opstend.workloads import isolation

    logging.getLogger("httpx").setLevel(logging.WARNING)  # not every question
    try:
        # First of all: no port listens without its rules.
        print(isolation.apply(install=False))
        RULES_FAILED.unlink(missing_ok=True)
    except Exception as exc:  # the containers start as before; the agent tries again
        print(f"WARNING: the workload firewall could not be loaded before the containers: {exc}")
        if isolation.unprotected():
            _leave(RULES_FAILED, str(exc))
    code, shown = _run(["systemctl", "show", UNIT, "--property=ExecStart", "--value"])
    filters = distro_filters(shown) if code == 0 else None
    if filters is None:
        return 0
    applications = asyncio.run(moved(config_path))
    if not applications:
        return 0
    _leave(WITHHELD, json.dumps(applications))
    wanted = to_start(_run, filters, applications)
    if wanted is None:
        return 0
    _leave(TO_START, json.dumps(wanted))
    code, out = _run(["systemctl", "start", "--no-block", OURS])
    if code != 0:
        print(f"{OURS} cannot be started: {out.strip()[:300]}")
        return 0
    print(f"not started, as they now run elsewhere: {', '.join(applications)}")
    return SKIP


def boot_containers() -> int:
    """`opstend boot-containers`, the start of `OURS`. Always 0: a failed unit would take
    down what it did start."""
    try:
        wanted = json.loads(TO_START.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"nothing to start: {exc}")
        return 0
    for container in wanted:
        # One by one: one that fails keeps none of the others from starting.
        code, out = _run(["podman", "start", container])
        if code != 0:
            print(f"container {container[:12]} did not start: {out.strip()[:300]}")
    return 0
