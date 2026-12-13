"""`opstend proxmox-token` (root, on a Proxmox VE server OpsTend runs on): create OpsTend's
role, user and API token, and print them with what the API presents.

It takes no input: what it creates is fixed (`onboarding.proxmox`: the role `OpsTend`
with every privilege, the user `opstend@pve`, a token without privilege separation) -
the same as an adoption with the root login. It removes nothing: while OpsTend still
works with an earlier token, the new one gets a new name (`opstend-<UTC time>`), so a
run that fails halfway never leaves OpsTend without a token. It prints one JSON object:
the token's id and secret, the version, the node and, in a cluster, its name and members,
and the certificate to pin - the cluster's CA in a cluster (every member is trusted, as
after an adoption), otherwise the certificate the API serves.

`opstend proxmox-token --prune <name>` is the second fixed call, made once OpsTend has
stored and checked the new token: it removes OpsTend's other tokens (only names of
`TOKEN_NAMES`, only of the user `opstend@pve`) and keeps `<name>`, which must exist.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opstend.onboarding.proxmox import PRIVILEGES, ROLE, TOKEN_NAME, TOKEN_NAMES, USER

PVE = Path("/etc/pve")
CLUSTER_CA = PVE / "pve-root-ca.pem"
# The API serves an uploaded certificate (`pveproxy-ssl.pem`) when there is one.
SERVED = (PVE / "local" / "pveproxy-ssl.pem", PVE / "local" / "pve-ssl.pem")

Run = Callable[[list[str]], str]


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=60).stdout


def _json(run: Run, argv: list[str]) -> Any:
    return json.loads(run([*argv, "--output-format", "json"]) or "null")


def version_of(text: str) -> str:
    """`pve-manager/9.2.2/b9984c6d90a4bd80 (running kernel: …)` -> `9.2.2`."""
    first = text.strip().split(" ", 1)[0]
    parts = first.split("/")
    return parts[1] if len(parts) > 1 and parts[0] == "pve-manager" else ""


def status_facts(status: list[dict[str, Any]]) -> dict[str, Any]:
    cluster = next((s.get("name") for s in status if s.get("type") == "cluster"), None)
    members = [
        {
            "name": str(s["name"]),
            "ip": str(s.get("ip") or ""),
            "online": bool(s.get("online")),
            "local": bool(s.get("local")),
        }
        for s in status
        if s.get("type") == "node" and s.get("name")
    ]
    node = next((m["name"] for m in members if m["local"]), "")
    return {"cluster": cluster, "members": members, "node": node}


def _tokens(run: Run) -> list[str]:
    return [
        str(t.get("tokenid")) for t in _json(run, ["pveum", "user", "token", "list", USER]) or []
    ]


def ensure_token(
    run: Run, now: Callable[[], datetime] = lambda: datetime.now(UTC)
) -> tuple[str, str]:
    """Role, user, permission and a new token: what `Admin.ensure_token` does over the API,
    but an earlier token of OpsTend stays (`prune` removes it later)."""
    roles = {r.get("roleid") for r in _json(run, ["pveum", "role", "list"]) or []}
    verb = "modify" if ROLE in roles else "add"
    run(["pveum", "role", verb, ROLE, "--privs", PRIVILEGES])
    users = {u.get("userid") for u in _json(run, ["pveum", "user", "list"]) or []}
    if USER not in users:
        run(["pveum", "user", "add", USER, "--comment", "OpsTend"])
    run(["pveum", "acl", "modify", "/", "--users", USER, "--roles", ROLE, "--propagate", "1"])
    tokens = _tokens(run)
    name = TOKEN_NAME
    if any(TOKEN_NAMES.fullmatch(t) for t in tokens):
        name = f"{TOKEN_NAME}-{now().astimezone(UTC):%Y%m%d%H%M%S}"
    if name in tokens:
        raise ValueError(f"the token {name} exists already; try again")
    made = _json(
        run,
        ["pveum", "user", "token", "add", USER, name, "--privsep", "0", "--comment", "OpsTend"],
    )
    return str(made["full-tokenid"]), str(made["value"])


def prune(run: Run, keep: str) -> list[str]:
    """Remove OpsTend's tokens but `keep`; returns the names removed. Refuses a name that
    is not one of OpsTend's, or one that does not exist (nothing would be left)."""
    if not TOKEN_NAMES.fullmatch(keep):
        raise ValueError("not one of OpsTend's token names")
    tokens = _tokens(run)
    if keep not in tokens:
        raise ValueError(f"the token {keep} is not there")
    gone = [t for t in tokens if t != keep and TOKEN_NAMES.fullmatch(t)]
    for name in gone:
        run(["pveum", "user", "token", "remove", USER, name])
    return gone


def pem_to_pin(cluster: str | None, read: Callable[[Path], str | None]) -> str:
    if cluster:
        return read(CLUSTER_CA) or ""
    for path in SERVED:
        if found := read(path):
            return found
    return ""


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="ascii")[:65536]
    except OSError:
        return None


def collect(
    run: Run = _run,
    read: Callable[[Path], str | None] = _read,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    facts = status_facts(_json(run, ["pvesh", "get", "/cluster/status"]) or [])
    version = version_of(run(["pveversion"]))
    token_id, secret = ensure_token(run, now)
    return {
        "token_id": token_id,
        "secret": secret,
        "version": version,
        **facts,
        "pem": pem_to_pin(facts["cluster"], read),
    }


def cli(is_pve: Callable[[], bool] = lambda: PVE.is_dir(), prune_keep: str | None = None) -> int:
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    try:
        found = (
            collect()
            if prune_keep is None
            else {"kept": prune_keep, "removed": prune(_run, prune_keep)}
        )
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
        reason = getattr(exc, "stderr", "") or str(exc)
        print(str(reason).strip()[-300:], file=sys.stderr)
        return 1
    print(json.dumps(found))
    return 0
