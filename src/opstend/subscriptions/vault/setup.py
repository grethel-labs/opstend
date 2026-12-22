"""Connecting OpsTend to the password manager.

The account's sign-in is checked by one run before it is kept, and it is kept only when
the account is a confirmed plain member of the set organisation: any higher role would
show it more than what was shared. The sign-in lies in OpenBao under `services/`, which
only OpsTend reads; the state keeps the name of the organisation.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from opstend import openbao, secretstore
from opstend.subscriptions.vault import client
from opstend.subscriptions.vault.errors import VaultUnavailable

if TYPE_CHECKING:
    from opstend.runtime import Runtime
    from opstend.subscriptions.vault.snapshot import SyncResult

META = "subscriptions_vault"
PATH = "services/password-manager"
TARGET = "subscriptions:vault"


class SetupFailed(Exception):
    """Why the account was not connected: not_an_api_key, no_password_manager, no_openbao,
    no_organisation, not_confirmed, wrong_role, or a code of `client.CODES`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Connection:
    organisation: str
    # Pinned at connect: anybody who has an organisation may invite the account into it,
    # under any name.
    organisation_id: str


def connection(rt: Runtime) -> Connection | None:
    stored = rt.store.meta(META)
    if not stored:
        return None
    doc = json.loads(stored)
    return Connection(str(doc["organisation"]), str(doc["organisation_id"]))


def _bao(rt: Runtime) -> openbao.Client:
    bao = secretstore.client(rt)
    if bao is None:
        raise VaultUnavailable("no_openbao")
    return bao


async def credentials(rt: Runtime) -> client.Credentials | None:
    """The sign-in from OpenBao; None when none is there. Raises `openbao.Unavailable`."""
    bao = _bao(rt)
    try:
        data, _version = await asyncio.to_thread(bao.fields, PATH)
    except KeyError:
        return None
    return client.Credentials(data["client_id"], data["client_secret"], data["password"])


async def connect(
    rt: Runtime, organisation: str, client_id: str, client_secret: str, password: str, user: str
) -> SyncResult:
    """Check the sign-in and keep it. Raises `SetupFailed` and keeps nothing. Answers what
    was read: every entry is new, unless it was noted before."""
    from opstend.subscriptions.vault import snapshot

    organisation = organisation.strip()
    if not client_id.startswith("user.") or not client_secret or not password:
        raise SetupFailed("not_an_api_key")
    workload = client.provider(rt)
    if workload is None:
        raise SetupFailed("no_password_manager")
    if secretstore.client(rt) is None:
        raise SetupFailed("no_openbao")
    creds = client.Credentials(client_id, client_secret, password)
    try:
        contents = await client.read(rt, workload, organisation, creds)
    except client.RunFailed as failed:
        code: str | None = failed.code
        found = None
    else:
        code, found = snapshot.trouble(organisation, contents)
    if code is not None or found is None:
        raise SetupFailed(code or "no_organisation")
    bao = _bao(rt)

    def write() -> None:
        try:
            _data, version = bao.fields(PATH)
        except KeyError:
            version = 0
        fields = {"client_id": client_id, "client_secret": client_secret, "password": password}
        bao.write_fields(PATH, fields, cas=version)

    await asyncio.to_thread(write)
    pinned = {"organisation": organisation, "organisation_id": found.id}
    await rt.write({"op": "meta", "key": META, "value": json.dumps(pinned)})
    snapshot.forget(rt)
    # This read counts as the first: the caller follows its entries (`job._Connect`), and
    # the next sync names only what changed since.
    changed = await snapshot.accept(rt, found.id, contents)
    rt.audit.record(
        user, "subscriptions.vault.connect", TARGET, detail={"organisation": organisation}
    )
    return snapshot.SyncResult(snapshot.status(rt), changed)


async def disconnect(rt: Runtime, user: str) -> None:
    """Forget the sign-in, what was read and what was noted."""
    from opstend.subscriptions.vault import snapshot

    bao = _bao(rt)
    await asyncio.to_thread(bao.delete, PATH)
    await rt.write({"op": "meta", "key": META, "value": ""})
    for doc in rt.store.list(snapshot.KIND):
        await rt.write({"op": "delete", "kind": snapshot.KIND, "id": doc["id"]})
    snapshot.forget(rt)
    rt.audit.record(user, "subscriptions.vault.disconnect", TARGET)
