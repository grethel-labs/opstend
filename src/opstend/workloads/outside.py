"""Backups outside the fleet: where they go, and what is there.

The settings live in the cluster's data; the credentials and the repository password are
stored encrypted like every secret. Only your own machines copy backups out: a machine
that only carries out never gets the credentials of the storage.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from pydantic import Field

from opstend.core import inflight
from opstend.core.models import Model, Node, Trust, trust_of
from opstend.core.store import Store
from opstend.i18n import tr
from opstend.secrets import Vault
from opstend.workloads import locations
from opstend.workloads.locations import Keep, describe_target
from opstend.workloads.plan import OPSTEND

META = "offsite"  # {"target": …, "secrets": {name: secret id}, "keep": …, "set_at": …}
SECRETS = ("password", "access_key", "secret_key", "ssh_key")
TIMEOUT = 6 * 3600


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
    return describe_target(target)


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


class Failed(RuntimeError):
    """The operation failed. `remote` is the rclone remote as rclone left it when it
    changed it all the same (a rotated token): the caller keeps it, never shows it."""

    def __init__(self, message: str, remote: str = "") -> None:
        super().__init__(message)
        self.remote = remote
        self.stopped = False  # the command was ended with its job
        self.silent = False  # it ended without a word: cut off rather than refused


class Refused(Failed):
    """The storage said no for a reason the caller explains (see `offsite.OffsiteError`)."""

    def __init__(self, message: str, kind: str, remote: str = "") -> None:
        super().__init__(message, remote)
        self.kind = kind
        # What the check of a damaged repository touches: {"affected": snapshots or None}.
        self.damage: dict[str, Any] | None = None


def _json(stdout: str) -> Any:
    """The last line of stdout as JSON, or None."""
    try:
        return json.loads(stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def _refusal(stdout: str) -> dict[str, Any] | None:
    """The refusal `opstend offsite` printed as its last line, if it did."""
    found = _json(stdout)
    return found if isinstance(found, dict) and "refused" in found else None


async def call(
    runner: Any, body: bytes, timeout: float = TIMEOUT, stop: bool = False
) -> dict[str, Any]:
    """Run one operation through the agent of the machine `runner` reaches. The answer
    may hold `remote` (see `Failed`). An error quotes stdout only when it is not a line
    of JSON: answers and refusals can hold a remote, which must never be shown or logged."""
    # `stop`: ended with its job (`opstend offsite` then ends what it runs and answers).
    with inflight.stoppable(stop, keep_result=stop):
        result = await runner.run(
            [OPSTEND, "offsite"], input_data=body, check=False, timeout=timeout
        )
    if result.code != 0:
        refusal = _refusal(result.stdout or "")
        kind = str((refusal or {}).get("refused") or "")
        remote = str((refusal or {}).get("remote") or "")
        if kind:
            said_no = Refused(result.stderr.strip()[-500:], kind, remote)
            damage = (refusal or {}).get("damage")
            said_no.damage = damage if isinstance(damage, dict) else None
            refused: Failed = said_no
        else:
            said = result.stderr or (
                "" if _json(result.stdout or "") is not None else result.stdout
            )
            reason = said.strip()[-500:] or tr(
                "the copy ended without saying why: it was stopped, or the machine ran "
                "short of memory"
            )
            refused = Failed(
                tr("The storage outside could not be used: {reason}", reason=reason), remote
            )
            refused.silent = not said.strip()
        refused.stopped = getattr(result, "stopped", False)
        raise refused
    return dict(json.loads(result.stdout.strip().splitlines()[-1]))


async def configure(
    wanted: Settings,
    given: dict[str, str],
    *,
    store: Store,
    vault: Vault,
    write: Callable[[dict[str, Any]], Any],
    ops: Any,
    nodes: dict[str, Any],
) -> dict[str, Any]:
    """The single storage of before locations, as the first backup target: it is tested
    from every machine and saved as that location (a new one when there is none or it is
    of another kind), and the first target of the rules keeps as many copies as asked. A
    new repository gets a password made here, returned once so that a person can keep it
    too.
    """
    kind = wanted.target.kind
    # Another kind used to replace the single storage: now it is a new location, put in
    # front of the others, and the old one stays until someone removes it.
    first = locations.chosen(store, None)
    if first is not None and first.kind != kind:
        first = None
    dumped = wanted.target.model_dump()
    target = {k: dumped[k] for k in locations.TARGET_KEYS[kind] if dumped[k] not in ("", None)}
    answer = await locations.save(
        store=store,
        vault=vault,
        write=write,
        ops=ops,
        nodes=nodes,
        location_id=first.id if first else None,
        name=first.name if first else locations.name_of({**target, "kind": kind}),
        kind=kind,
        target=target,
        append_only=first.append_only if first else False,
        given={k: v for k, v in given.items() if v},
    )
    found = [t for t in locations.rules(store).backup_targets if t.location != answer["id"]]
    chosen = locations.BackupTarget(location=answer["id"], keep=wanted.keep)
    await locations.write_rules(write, [chosen, *found])
    return {
        "created": answer["created"],
        "copies": answer["copies"],
        "password": answer["password"],
    }
