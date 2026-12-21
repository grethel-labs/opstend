"""One run of the password manager's own client beside Vaultwarden.

The vaultwarden application has a second, idle service whose image holds Bitwarden's
command-line client and a small script. For each read OpsTend runs that script in a
one-off container (`update_ops.exchange`): it signs in only when needed, unlocks, reads,
locks and ends. No port is opened and nothing stays unlocked.

The script gets on stdin::

    {"format": 1, "client_id": …, "client_secret": …, "password": …, "organisation": …,
     "key": …}

and prints one of::

    {"format": 1, "sealed": …}
    {"format": 1, "error": "sign_in_failed" | "wrong_password" | "rate_limited" | "unreachable"}

`key` is made here for one run and `sealed` is AES-256-GCM under it (nonce first), of::

    {"organisations": [{"id", "name", "type", "status"}],
     "collections": [{"id", "name", "organizationId"}],
     "items": [{"id", "organizationId", "collectionIds", "uris", "username", "password",
                "totp", "fields": [{"name", "value"}], "revisionDate"}]}

Whatever runs the container may write its output down, which is why the contents leave it
sealed. The key stays in this process and goes to the script on stdin only. Nothing of what
was printed or opened, and nothing of what the run raised, is logged, put in an error or
kept on an exception.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from opstend.system_services import provides
from opstend.workloads.backends import Unsupported
from opstend.workloads.models import Workload, WorkloadState

if TYPE_CHECKING:
    from opstend.runtime import Runtime

SLOT = "password-manager"
SERVICE = "vault-client"
COMMAND = ["opstend-vault-read"]
TIMEOUT = 90
MAX_OUTPUT = 6 * 1024 * 1024  # sealed and in base64, a third larger than what it holds
SEALED_AS = b"opstend-vault-read/1"
CODES = ("sign_in_failed", "wrong_password", "rate_limited", "unreachable")  # the script's
UNSUPPORTED = "unsupported"  # where the application runs, nothing can be run beside it


class RunFailed(Exception):
    """A run that brought nothing; `code` is one of `CODES`, or `UNSUPPORTED`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Credentials:
    """The sign-in of OpsTend's own account."""

    client_id: str
    client_secret: str = field(repr=False)
    password: str = field(repr=False)


@dataclass(frozen=True)
class Item:
    id: str
    organisation: str
    collections: tuple[str, ...]
    uris: tuple[str, ...]
    revision: str
    username: str = field(default="", repr=False)
    password: str = field(default="", repr=False)
    totp: str = field(default="", repr=False)
    custom: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Organisation:
    id: str
    name: str
    role: int  # 0 owner, 1 admin, 2 user, 3 manager, 4 custom
    status: int  # 2 confirmed


@dataclass(frozen=True)
class Collection:
    id: str
    name: str
    organisation: str


@dataclass(frozen=True)
class Contents:
    organisations: tuple[Organisation, ...]
    collections: tuple[Collection, ...]
    items: tuple[Item, ...] = field(repr=False)


def provider(rt: Runtime) -> str | None:
    """The running application that is the password manager, by its id."""
    adapters = dict(rt.adapters())
    for doc in rt.store.list("workload"):
        if doc.get("state") != WorkloadState.RUNNING:
            continue
        if doc.get("environment", "production") != "production":
            continue
        if SLOT in provides(adapters, Workload.model_validate(doc)):
            return str(doc["id"])
    return None


async def read(rt: Runtime, workload: str, organisation: str, creds: Credentials) -> Contents:
    """What OpsTend's account sees now; `organisation` is its id, or its name while it
    is not connected. Raises `RunFailed`."""
    key = AESGCM.generate_key(256)
    stdin = json.dumps(
        {
            "format": 1,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "password": creds.password,
            "organisation": organisation,
            "key": base64.b64encode(key).decode(),
        }
    ).encode()
    failure = None
    try:
        ops: Any = rt.backend
        _code, printed = await ops.backup_ops().exchange(
            workload, COMMAND, SERVICE, stdin, {}, TIMEOUT
        )
    except asyncio.CancelledError:
        raise
    except Unsupported:
        printed, failure = None, UNSUPPORTED
    except Exception:
        printed = None
    # Outside the handler on purpose: an error raised inside it would keep the first one,
    # and with it what was printed, as its context.
    found = None if printed is None else _parse(printed, key)
    if isinstance(found, Contents):
        return found
    raise RunFailed(found or failure or "unreachable")


def _parse(printed: str, key: bytes) -> Contents | str | None:
    """The contents, the code of a failure, or None for anything else."""
    if len(printed) > MAX_OUTPUT:
        return None
    try:
        doc = json.loads(printed)
        if doc["format"] != 1:
            return None
        if "error" in doc:
            return str(doc["error"]) if doc["error"] in CODES else None
        token = base64.b64decode(doc["sealed"], validate=True)
        data = json.loads(AESGCM(key).decrypt(token[:12], token[12:], SEALED_AS))
        return Contents(
            organisations=tuple(
                Organisation(str(o["id"]), str(o["name"]), int(o["type"]), int(o["status"]))
                for o in data["organisations"]
            ),
            collections=tuple(
                Collection(str(c["id"]), str(c["name"]), str(c["organizationId"]))
                for c in data["collections"]
            ),
            items=tuple(_item(i) for i in data["items"]),
        )
    except (InvalidTag, ValueError, KeyError, TypeError, AttributeError):
        return None


def _item(i: dict[str, Any]) -> Item:
    return Item(
        id=str(i["id"]),
        organisation=str(i.get("organizationId") or ""),
        collections=tuple(str(c) for c in i.get("collectionIds") or ()),
        uris=tuple(str(u) for u in i.get("uris") or () if u),
        revision=str(i.get("revisionDate") or ""),
        username=str(i.get("username") or ""),
        password=str(i.get("password") or ""),
        totp=str(i.get("totp") or ""),
        custom={str(f["name"]): str(f.get("value") or "") for f in i.get("fields") or ()},
    )
