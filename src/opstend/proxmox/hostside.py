"""`opstend proxmox-token` (root, on a Proxmox VE server OpsTend runs on): create OpsTend's
role, user and API token, and print them with what the API presents.

It takes no input: what it creates is fixed (`onboarding.proxmox`: the role `OpsTend`
with exactly OpsTend's privileges, the user `opstend@pve`, the token `opstend` without
privilege separation) - the same as an adoption with the root login. An earlier token of
that name is replaced, so a second run leaves one working token. It prints one JSON object:
the token's id and secret, the version, the node and, in a cluster, its name and members,
and the certificate to pin - the cluster's CA in a cluster (every member is trusted, as
after an adoption), otherwise the certificate the API serves.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from opstend.onboarding.proxmox import PRIVILEGES, ROLE, TOKEN_NAME, USER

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


def ensure_token(run: Run) -> tuple[str, str]:
    """Role, user, permission and a fresh token: what `Admin.ensure_token` does over the API."""
    roles = {r.get("roleid") for r in _json(run, ["pveum", "role", "list"]) or []}
    verb = "modify" if ROLE in roles else "add"
    run(["pveum", "role", verb, ROLE, "--privs", PRIVILEGES])
    users = {u.get("userid") for u in _json(run, ["pveum", "user", "list"]) or []}
    if USER not in users:
        run(["pveum", "user", "add", USER, "--comment", "OpsTend"])
    run(["pveum", "acl", "modify", "/", "--users", USER, "--roles", ROLE, "--propagate", "1"])
    tokens = _json(run, ["pveum", "user", "token", "list", USER]) or []
    if any(t.get("tokenid") == TOKEN_NAME for t in tokens):
        run(["pveum", "user", "token", "remove", USER, TOKEN_NAME])
    made = _json(
        run,
        ["pveum", "user", "token", "add", USER, TOKEN_NAME, "--privsep", "0",
         "--comment", "OpsTend"],
    )  # fmt: skip
    return str(made["full-tokenid"]), str(made["value"])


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


def collect(run: Run = _run, read: Callable[[Path], str | None] = _read) -> dict[str, Any]:
    facts = status_facts(_json(run, ["pvesh", "get", "/cluster/status"]) or [])
    version = version_of(run(["pveversion"]))
    token_id, secret = ensure_token(run)
    return {
        "token_id": token_id,
        "secret": secret,
        "version": version,
        **facts,
        "pem": pem_to_pin(facts["cluster"], read),
    }


def cli(is_pve: Callable[[], bool] = lambda: PVE.is_dir()) -> int:
    if not is_pve():
        print("this machine is not a Proxmox VE server (no /etc/pve)", file=sys.stderr)
        return 2
    try:
        found = collect()
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
        reason = getattr(exc, "stderr", "") or str(exc)
        print(str(reason).strip()[-300:], file=sys.stderr)
        return 1
    print(json.dumps(found))
    return 0
