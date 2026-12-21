"""A stand-in for the client run beside Vaultwarden, and a fleet that has it.

Every value here is made up.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ORG = "11111111-1111-1111-1111-111111111111"
OTHER_ORG = "22222222-2222-2222-2222-222222222222"
HOUSEHOLD = "c0000000-0000-0000-0000-000000000001"
ANNA = "c0000000-0000-0000-0000-000000000002"
CLIENT_ID = "user.33333333-3333-3333-3333-333333333333"
CLIENT_SECRET = "madeUpClientSecret0123456789"
PASSWORD = "made-up master password"
SECRETS = (CLIENT_SECRET, PASSWORD, "made-up-value")


def item(
    number: int,
    collection: str = HOUSEHOLD,
    uris: tuple[str, ...] = ("https://www.netflix.com/login",),
    fields: dict[str, str] | None = None,
    organisation: str = ORG,
    revision: str = "2026-12-21T05:00:00Z",
    totp: str | None = None,
) -> dict[str, Any]:
    return {
        "id": f"i{number}",
        "organizationId": organisation,
        "collectionIds": [collection],
        "uris": list(uris),
        "username": f"made-up-value-user-{number}",
        "password": f"made-up-value-pass-{number}",
        "totp": totp,
        "fields": [{"name": k, "value": v} for k, v in (fields or {}).items()],
        "revisionDate": revision,
    }


def contents(*items: dict[str, Any], role: int = 2, status: int = 2) -> dict[str, Any]:
    return {
        "organisations": [
            {"id": ORG, "name": "OpsTend", "type": role, "status": status},
            {"id": OTHER_ORG, "name": "somebody else", "type": 0, "status": 2},
        ],
        "collections": [
            {"id": HOUSEHOLD, "name": "Household", "organizationId": ORG},
            {"id": ANNA, "name": "anna", "organizationId": ORG},
        ],
        "items": list(items),
    }


def sealed(key: str, data: Any) -> str:
    """The line the client prints: `data` under the key of this run."""
    nonce = os.urandom(12)
    opened = json.dumps(data).encode()
    token = nonce + AESGCM(base64.b64decode(key)).encrypt(nonce, opened, b"opstend-vault-read/1")
    return json.dumps({"format": 1, "sealed": base64.b64encode(token).decode()})


class FakeRun:
    """What `update_ops.exchange` does for the client: one run per call."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = contents(item(1))
        self.error: str | None = None
        self.raises: BaseException | None = None
        self.printed: str | None = None
        self.calls: list[dict[str, Any]] = []
        self.running = 0
        self.most_at_once = 0

    async def exchange(self, workload_id, command, service, stdin, env, timeout):
        import asyncio

        self.calls.append(
            {"workload": workload_id, "command": command, "service": service,
             "stdin": json.loads(stdin), "env": env}
        )  # fmt: skip
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        await asyncio.sleep(0)
        self.running -= 1
        if self.raises is not None:
            raise self.raises
        if self.printed is not None:
            return 1, self.printed
        if self.error is not None:
            return 1, json.dumps({"format": 1, "error": self.error})
        return 0, sealed(self.calls[-1]["stdin"]["key"], self.data)


class Backend:
    def __init__(self, run: FakeRun) -> None:
        self.run = run

    def backup_ops(self) -> FakeRun:
        return self.run


def with_vaultwarden(rt) -> FakeRun:
    """A running application that fills the password-manager slot, and its client."""
    found = next(d for d in rt.store.list("workload") if d.get("state") == "running")
    rt.store.put(
        "workload",
        "vaultwarden",
        {**found, "id": "vaultwarden", "name": "Vaultwarden", "adapter": "made-up-adapter",
         "definition": {"provides": ["password-manager"]}},
    )  # fmt: skip
    run = FakeRun()
    rt.backend = Backend(run)
    return run
