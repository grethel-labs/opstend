"""Backups outside the fleet: where they go, and what is there.

The settings live in the cluster's data; the credentials and the repository password are
stored encrypted like every secret. Only your own machines copy backups out: a machine
that only carries out never gets the credentials of the storage.
"""

from __future__ import annotations

import json
import secrets as random
from collections.abc import Callable
from typing import Any

from pydantic import Field

from opstend.core.models import Model, Node, Trust, trust_of, utcnow
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.secrets import Vault
from opstend.workloads.plan import OPSTEND

META = "offsite"  # {"target": …, "secrets": {name: secret id}, "keep": …, "set_at": …}
SECRETS = ("password", "access_key", "secret_key", "ssh_key")
TIMEOUT = 6 * 3600


class Keep(Model):
    daily: int = Field(default=7, ge=0, le=366)
    weekly: int = Field(default=4, ge=0, le=520)
    monthly: int = Field(default=6, ge=0, le=240)


class Target(Model):
    kind: str = Field(pattern="^(s3|sftp)$")
    endpoint: str = Field(default="", max_length=300)  # s3
    bucket: str = Field(default="", max_length=63)
    prefix: str = Field(default="", max_length=200)
    region: str = Field(default="", max_length=40)
    host: str = Field(default="", max_length=253)  # sftp
    port: int = Field(default=22, ge=1, le=65535)
    user: str = Field(default="", max_length=32)
    path: str = Field(default="", max_length=300)
    host_key: str = Field(default="", max_length=1300)  # "ssh-ed25519 AAAA…"


class Settings(Model):
    target: Target
    keep: Keep = Field(default_factory=Keep)


def settings(store: Store) -> dict[str, Any] | None:
    found = store.meta(META)
    return dict(json.loads(found)) if found else None


def secret_id(name: str) -> str:
    return f"offsite:{name}"


def describe(target: dict[str, Any]) -> str:
    if target.get("kind") == "s3":
        folder = str(target.get("prefix") or "").strip("/")
        base = f"{target.get('endpoint')}/{target.get('bucket')}"
        return f"{base}/{folder}" if folder else base
    return f"{target.get('user')}@{target.get('host')}:{target.get('path')}"


def copy_of(record: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
    """The state of a backup's copy in the storage set up **now**: a copy that went to
    an earlier storage does not count.
    """
    found = dict(record.get("outside") or {})
    return found if found.get("to") == describe(target) else {}


def may_copy(node: Node | None) -> bool:
    """Only your own machines get the storage's credentials."""
    return node is not None and trust_of(node.labels) == Trust.MEMBER


def request(op: str, target: dict[str, Any], values: dict[str, str], **more: Any) -> bytes:
    body = {"op": op, "target": target, "secrets": values, **more}
    return (json.dumps(body) + "\n").encode()


def reveal(vault: Vault, stored: dict[str, Any]) -> dict[str, str]:
    return {name: vault.reveal(sid) for name, sid in stored.get("secrets", {}).items()}


class Refused(RuntimeError):
    """The storage said no for a reason the caller explains (see `offsite.OffsiteError`)."""

    def __init__(self, message: str, kind: str) -> None:
        super().__init__(message)
        self.kind = kind


async def call(runner: Any, body: bytes, timeout: float = TIMEOUT) -> dict[str, Any]:
    """Run one operation through the agent of the machine `runner` reaches."""
    result = await runner.run([OPSTEND, "offsite"], input_data=body, check=False, timeout=timeout)
    if result.code != 0:
        try:
            kind = str(json.loads(result.stdout.strip().splitlines()[-1])["refused"])
        except (ValueError, IndexError, KeyError, TypeError):
            kind = ""
        if kind:
            raise Refused(result.stderr.strip()[-500:], kind)
        raise RuntimeError(
            tr(
                "The storage outside could not be used: {reason}",
                reason=(result.stderr or result.stdout).strip()[-500:],
            )
        )
    return dict(json.loads(result.stdout.strip().splitlines()[-1]))


async def configure(
    wanted: Settings,
    given: dict[str, str],
    *,
    store: Store,
    vault: Vault,
    write: Callable[[dict[str, Any]], Any],
    runner: Any,
) -> dict[str, Any]:
    """Try the storage with these settings, then remember them. A new repository gets a
    password made here, returned once so that a person can keep it too.
    """
    previous = settings(store) or {}
    values: dict[str, str] = {}
    for name in SECRETS:
        value = given.get(name, "")
        held = previous.get("secrets", {}).get(name)
        if not value and held:
            value = vault.reveal(held)
        if value:
            values[name] = value
    made = "password" not in values
    if made:
        values["password"] = random.token_urlsafe(32)
    target = wanted.target.model_dump()
    answer = await call(runner, request("check", target, values))
    if made and not answer.get("created"):
        raise RuntimeError(tr("There is a repository already. Enter its password to use it."))
    ids = {}
    for name, value in values.items():
        sid = secret_id(name)
        doc = vault.seal(sid, value, label=f"offsite: {name}", owner=META)
        await write({"op": "put", "kind": "secret", "id": sid, "data": doc})
        ids[name] = sid
    record = {
        "target": target,
        "secrets": ids,
        "keep": wanted.keep.model_dump(),
        "set_at": utcnow().isoformat(),
    }
    await write({"op": "meta", "key": META, "value": json.dumps(record)})
    return {
        "created": bool(answer.get("created")),
        "copies": int(answer.get("copies", 0)),
        "password": values["password"] if made else None,
    }
