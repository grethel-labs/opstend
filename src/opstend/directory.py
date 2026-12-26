"""One private FreeIPA provider per fleet, selected at first setup.

OpsTend works in the Directory with an account of its own (`opstend`, role `OpsTend`),
made once from an administrator's login that is used for nothing else and kept nowhere
(`make_account`). The account's password is OpsTend access data (owner
`integration/directory`, sealed with the cluster key like a Proxmox token), so names
and hosts can be handled while OpenBao is down. It belongs to one Directory (its
hostname, address and CA): after a switch to another one, a new account is needed.
OpsTend replaces the password every 30 days by itself (FreeIPA lets passwords expire
after 90 days), keeping the next one before it switches, so a failure on the way never
leaves it without a working password.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, Field, SecretStr

from opstend.adapters import freeipa
from opstend.config import DirectoryConfig, DirectoryMode
from opstend.core.jobs import JobError
from opstend.core.models import Severity
from opstend.i18n import said, tr, trn
from opstend.selfmanage.reconciler import Incident

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "directory"
SETTINGS = "settings"
OBSERVATION = "observation"
INTERVAL = timedelta(minutes=1)
EXPIRES = 3 * INTERVAL
# Three observations in a row without an answer make an incident.
DOWN_AFTER = 3 * INTERVAL
ACCOUNT_SECRET = "directory-account"  # noqa: S105 - the id of the secret
ACCOUNT_NEXT = "directory-account-next"
ACCOUNT_OWNER = "integration/directory"
ROTATE = timedelta(days=30)


def _failure(exc: Exception, seconds: int) -> str:
    """What happened in an exchange with the Directory and what to do about it. Never
    empty: timeouts and a refused sign-in come without any text of their own."""
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        seconds = freeipa.REQUEST_SECONDS if isinstance(exc, httpx.TimeoutException) else seconds
        return trn(
            "The Directory did not answer within {seconds} second. Check that it is "
            "running, then try again.",
            "The Directory did not answer within {seconds} seconds. Check that it is "
            "running, then try again.",
            count=seconds,
            by="seconds",
            seconds=seconds,
        )
    if isinstance(exc, httpx.ConnectError):
        return tr(
            "OpsTend cannot reach the Directory. Check that it is running and that the "
            "network lets OpsTend reach it, then try again."
        )
    if isinstance(exc, httpx.HTTPStatusError):
        return tr(
            "The Directory answered with HTTP status {status}. Check that it is running "
            "properly, then try again.",
            status=exc.response.status_code,
        )
    if isinstance(exc, httpx.HTTPError):
        return tr(
            "The connection to the Directory broke off ({error}). Check that it is "
            "running, then try again.",
            error=type(exc).__name__,
        )
    if isinstance(exc, freeipa.Refused):
        return tr(
            "The Directory did not accept OpsTend's account. Make OpsTend's account again, "
            "then try again."
        )
    if not str(exc):
        return tr(
            "The Directory's certificate or OpsTend's account could not be checked. Check "
            "the Directory's connection, then try again."
        )
    return tr("The Directory refused a change: {reason}", reason=said(exc, 200))


@contextmanager
def explained(seconds: int) -> Iterator[None]:
    """A failed exchange with the Directory inside a job becomes a JobError that says
    why. `seconds`: the time the whole exchange may take."""
    try:
        yield
    except JobError:
        raise
    except (TimeoutError, httpx.HTTPError, RuntimeError) as exc:
        raise JobError(_failure(exc, seconds)) from exc


class ExternalConnection(BaseModel):
    hostname: str = Field(max_length=253, description="FreeIPA HTTPS hostname")
    address: str = Field(max_length=15, description="Private IPv4 address")
    ca_pem: str = Field(max_length=32768, description="FreeIPA CA certificate in PEM form")
    ca_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="Independently verified CA SHA-256"
    )

    def config(self) -> DirectoryConfig:
        return DirectoryConfig(
            hostname=self.hostname,
            address=IPv4Address(self.address),
            ca_file="",
            ca_sha256=self.ca_sha256,
        )


async def observed(rt: Runtime, connection: ExternalConnection) -> dict[str, Any]:
    """What a FreeIPA answers at this address with this authority. Saves nothing."""
    config = connection.config()
    if rt.demo:
        freeipa.authority(connection.ca_pem, config.ca_sha256)
        return {"checks": {}}
    async with asyncio.timeout(25):
        return dict(await freeipa.FreeIPA(config, ca_pem=connection.ca_pem).observe())


async def connect_external(rt: Runtime, connection: ExternalConnection) -> None:
    version = rt.store.version(KIND, SETTINGS)
    found = await observed(rt, connection)
    await _connect(rt, "own", connection, found["checks"], version)


class AccountRequest(BaseModel):
    username: str = Field(
        default="admin",
        min_length=1,
        max_length=255,
        description="A Directory administrator, used once to make OpsTend's account",
    )
    password: SecretStr = Field(
        min_length=1, max_length=1024, description="That administrator's password; kept nowhere"
    )


def binding(connection: dict[str, Any]) -> list[str]:
    return [connection["hostname"], connection["address"], connection["ca_sha256"]]


def _connection(rt: Runtime) -> ExternalConnection | None:
    saved = (rt.store.get(KIND, SETTINGS) or {}).get("connection")
    return ExternalConnection.model_validate(saved) if saved else None


def account(rt: Runtime) -> dict[str, Any] | None:
    """OpsTend's account in the selected Directory, if it has one there."""
    settings = rt.store.get(KIND, SETTINGS) or {}
    found = settings.get("account")
    connection = settings.get("connection")
    if not found or not connection or found.get("binding") != binding(connection):
        return None
    return dict(found)


def account_login(rt: Runtime) -> tuple[str, str] | None:
    found = account(rt)
    if found is None:
        return None
    try:
        return str(found["name"]), rt.vault.reveal(ACCOUNT_SECRET)
    except KeyError:
        return None


async def _keep_password(rt: Runtime, secret_id: str, password: str) -> None:
    sealed = rt.vault.seal(
        secret_id, password, label="Directory account opstend", owner=ACCOUNT_OWNER
    )
    await rt.write({"op": "put", "kind": "secret", "id": secret_id, "data": sealed})


async def _save_account(rt: Runtime, connection: ExternalConnection) -> None:
    settings = rt.store.get(KIND, SETTINGS) or {}
    settings["account"] = {
        "name": freeipa.ACCOUNT,
        "binding": binding(connection.model_dump()),
        "set_at": datetime.now(UTC).isoformat(),
    }
    await rt.write({"op": "put", "kind": KIND, "id": SETTINGS, "data": settings})


async def make_account(rt: Runtime, admin: str, password: str, progress: Any) -> dict[str, Any]:
    """Make OpsTend's account with an administrator's login, which lives in this task's
    memory only. Steps: check the Directory, make the role and account, read with it."""
    progress.plan(
        tr("Check the Directory's certificate"),
        tr("Sign in once as the administrator and make OpsTend's role and account"),
        tr("Read the Directory with OpsTend's account"),
    )
    connection = _connection(rt)
    if connection is None or selected(rt) == "disabled":
        raise JobError(tr("Connect a Directory first."))
    ipa = freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem)
    made = ""

    async def check() -> str:
        if not rt.demo:
            async with asyncio.timeout(25):
                await ipa.observe()
        return connection.hostname

    async def make() -> str:
        nonlocal made
        if rt.demo:
            made = freeipa.new_password()
            return tr("Role {role}, account {account}", role=freeipa.ROLE, account=freeipa.ACCOUNT)
        try:
            async with asyncio.timeout(60):
                made = await ipa.ensure_account(admin, password)
        except freeipa.Refused:
            raise JobError(
                tr("The Directory did not accept this administrator name and password.")
            ) from None
        return tr("Role {role}, account {account}", role=freeipa.ROLE, account=freeipa.ACCOUNT)

    result: dict[str, Any] = {"checks": {}}

    async def read() -> str:
        nonlocal result
        if not rt.demo:
            reader = freeipa.FreeIPA(
                connection.config(), ca_pem=connection.ca_pem, login=(freeipa.ACCOUNT, made)
            )
            async with asyncio.timeout(25):
                result = await reader.observe()
        await _keep_password(rt, ACCOUNT_SECRET, made)
        await _save_account(rt, connection)
        await _observed(rt, "connected", binding(connection.model_dump()), result)
        users = result["checks"].get("user_find")
        return (
            trn("{users} person", "{users} people", users=users, by="users")
            if users is not None
            else ""
        )

    await progress.step(0, check)
    await progress.step(1, make)
    await progress.step(2, read)
    return {"account": freeipa.ACCOUNT, "hostname": connection.hostname}


async def rotate_account(rt: Runtime, now: datetime | None = None) -> bool:
    """Replace the account's password when it is 30 days old. The next password is kept
    before FreeIPA gets it, so an interrupted change is finished on the next try."""
    found = account(rt)
    connection = _connection(rt)
    if found is None or connection is None or rt.demo:
        return False
    now = now or datetime.now(UTC)
    if now - datetime.fromisoformat(found["set_at"]) < ROTATE:
        return False
    current = rt.vault.reveal(ACCOUNT_SECRET)
    try:
        upcoming = rt.vault.reveal(ACCOUNT_NEXT)
    except KeyError:
        upcoming = freeipa.new_password()
        await _keep_password(rt, ACCOUNT_NEXT, upcoming)
    ipa = freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem)
    try:
        async with asyncio.timeout(25):
            await ipa.change_password(str(found["name"]), current, upcoming)
    except (TimeoutError, httpx.HTTPError, freeipa.Unavailable):
        # An earlier try may have changed it already: then the next one works.
        reader = freeipa.FreeIPA(
            connection.config(), ca_pem=connection.ca_pem, login=(str(found["name"]), upcoming)
        )
        try:
            async with asyncio.timeout(25):
                await reader.observe()
        except (TimeoutError, httpx.HTTPError, freeipa.Unavailable):
            return False
    await _keep_password(rt, ACCOUNT_SECRET, upcoming)
    await rt.write({"op": "delete", "kind": "secret", "id": ACCOUNT_NEXT})
    await _save_account(rt, connection)
    return True


async def _observed(rt: Runtime, state: str, bound: list[str], result: dict[str, Any]) -> None:
    now = datetime.now(UTC).isoformat()
    prior = rt.store.get(KIND, OBSERVATION) or {}
    # Since when the same Directory has not answered (None while it answers).
    since = None
    if state != "connected":
        same = prior.get("binding") == bound and prior.get("state") != "connected"
        since = (prior.get("unavailable_since") or prior.get("observed_at")) if same else now
    await rt.write({
        "op": "put", "kind": KIND, "id": OBSERVATION,
        "data": {
            "mode": selected(rt), "binding": bound,
            "observed_at": now,
            "state": state, "checks": result.get("checks", {}),
            "unavailable_since": since,
        },
    })  # fmt: skip


def incident(rt: Runtime, now: datetime | None = None) -> Incident | None:
    """An incident once the selected Directory has not answered for three observations in
    a row; it ends by itself when the Directory answers again."""
    if selected(rt) == "disabled":
        return None
    seen = rt.store.get(KIND, OBSERVATION) or {}
    since = seen.get("unavailable_since")
    if seen.get("state") == "connected" or not since:
        return None
    started = datetime.fromisoformat(since)
    if (now or datetime.now(UTC)) - started < DOWN_AFTER:
        return None
    host, address = (seen.get("binding") or ["?", "?"])[:2]
    return Incident(
        "directory-unreachable",
        "system/directory",
        tr("The Directory does not answer"),
        tr(
            "OpsTend has not reached the Directory {host} at {address} since {time}. "
            "Sign-ins with Directory accounts, names in its zone and joining hosts may not "
            "work; signing in to OpsTend itself is not affected.",
            host=host,
            address=address,
            time=started.strftime("%Y-%m-%d %H:%M UTC"),
        ),
        Severity.HIGH,
        "needs_operator",
        since=started,
    )


def managed(rt: Runtime) -> dict[str, Any] | None:
    return (rt.store.get(KIND, SETTINGS) or {}).get("managed")


async def connect_managed(
    rt: Runtime,
    connection: ExternalConnection,
    target: dict[str, Any],
    checks: dict[str, Any],
    version: int,
) -> None:
    await _connect(rt, "directory", connection, checks, version, target)


async def _connect(
    rt: Runtime,
    mode: DirectoryMode,
    connection: ExternalConnection,
    checks: dict[str, Any],
    version: int,
    target: dict[str, Any] | None = None,
) -> None:
    settings = rt.store.get(KIND, SETTINGS) or {}
    settings.update(
        mode=mode,
        connection=connection.model_dump(),
        verified={
            "mode": mode,
            "binding": [connection.hostname, connection.address, connection.ca_sha256],
            "observed_at": datetime.now(UTC).isoformat(),
            "state": "waiting" if rt.demo else "connected",
            "checks": checks,
        },
    )
    if target:
        settings["managed"] = target
    saved = await rt.write({
        "op": "put", "kind": KIND, "id": SETTINGS, "data": settings, "expect_version": version,
    })  # fmt: skip
    if not saved:
        raise JobError(tr("The target changed after the preview. Create a new preview."))


def selected(rt: Runtime) -> str:
    default = "directory" if rt.config.directory is not None else "disabled"
    return str((rt.store.get(KIND, SETTINGS) or {}).get("mode", default))


def address(rt: Runtime) -> str | None:
    """The private address of the selected Directory, or None when none is selected or
    known yet."""
    if selected(rt) == "disabled":
        return None
    saved = (rt.store.get(KIND, SETTINGS) or {}).get("connection")
    if saved:
        return str(saved["address"])
    return str(rt.config.directory.address) if rt.config.directory else None


async def select(rt: Runtime, mode: DirectoryMode) -> None:
    await rt.write({"op": "put", "kind": KIND, "id": SETTINGS, "data": {"mode": mode}})


def observation(rt: Runtime, age: timedelta) -> dict[str, Any] | None:
    settings = rt.store.get(KIND, SETTINGS) or {}
    connection = settings.get("connection")
    pinned = binding(connection) if connection else None
    candidates = (rt.store.get(KIND, OBSERVATION), settings.get("verified"))
    matching = [
        item
        for item in candidates
        if item and item["mode"] == selected(rt) and (pinned is None or item["binding"] == pinned)
    ]
    current = max(matching, key=lambda item: item["observed_at"], default=None)
    if current is None or datetime.now(UTC) - datetime.fromisoformat(current["observed_at"]) > age:
        return None
    return current


async def refresh(rt: Runtime) -> None:
    """The leader reads the selected provider and replicates a dated, redacted observation."""
    mode = selected(rt)
    saved = (rt.store.get(KIND, SETTINGS) or {}).get("connection")
    connection = ExternalConnection.model_validate(saved) if saved else None
    local = rt.config.managed_directory
    if (
        connection
        and mode == "directory"
        and local is not None
        and (managed(rt) or {}).get("node") == rt.config.node.id
        and (local.hostname, local.address, local.ca_sha256)
        == (connection.hostname, IPv4Address(connection.address), connection.ca_sha256)
    ):
        config: DirectoryConfig | None = local
    else:
        config = connection.config() if connection else rt.config.directory
    if rt.demo or mode == "disabled" or config is None or not rt.store.list("user"):
        return
    prior = observation(rt, INTERVAL)
    bound = [config.hostname, str(config.address), config.ca_sha256]
    if prior and prior["binding"] == bound:
        return
    login = account_login(rt) if config.username is None else None
    try:
        async with asyncio.timeout(25):
            result = await freeipa.FreeIPA(
                config, ca_pem=connection.ca_pem if connection else None, login=login
            ).observe()
        state = "connected"
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, freeipa.Unavailable):
        state, result = "unavailable", {}
    await _observed(rt, state, bound, result)
    if state == "connected" and login is not None:
        await rotate_account(rt)


def overview(rt: Runtime) -> dict[str, Any]:
    mode = selected(rt)
    seen = observation(rt, EXPIRES)
    return {
        "mode": mode,
        "state": seen["state"] if seen else ("disabled" if mode == "disabled" else "waiting"),
        "hostname": seen["binding"][0] if seen else None,
        "web_url": f"https://{seen['binding'][0]}/ipa/ui/"
        if seen and seen["state"] == "connected"
        else None,
        "observed_at": seen["observed_at"] if seen else None,
        "checks": seen["checks"] if seen else {},
        "managed": managed(rt),
        "account": (account(rt) or {}).get("name"),
        # What OpsTend keeps in the Directory and on the nodes (see directory_dns,
        # directory_resolver, directory_hosts): names only, never a secret.
        "names": sorted((rt.store.get(KIND, "records") or {}).get("records") or {}),
        "taken": sorted((rt.store.get(KIND, "records") or {}).get("taken") or []),
        "resolving_nodes": sorted((rt.store.get(KIND, "resolvers") or {}).get("nodes") or {}),
        "enrolled_hosts": sorted((rt.store.get(KIND, "hosts") or {}).get("hosts") or {}),
        "unavailable_since": (rt.store.get(KIND, OBSERVATION) or {}).get("unavailable_since"),
        "setup_available": rt.config.managed_directory is not None
        and not rt.demo
        and rt.raft.leader_id == rt.config.node.id,
    }


def describe(rt: Runtime) -> tuple[str, str]:
    current = overview(rt)
    if current["mode"] == "directory" and current["managed"]:
        target = current["managed"]
        if current["state"] != "connected":
            return "managed", tr(
                "Grethel Labs Directory at {host} could not be verified.", host=target["hostname"]
            )
        return "managed", tr(
            "Grethel Labs Directory at {host}, realm {realm}.",
            host=target["hostname"],
            realm=target["realm"],
        )
    if current["state"] == "connected":
        return "external", tr("Private FreeIPA directory at {host}.", host=current["hostname"])
    if current["state"] == "unavailable":
        return "none", tr("FreeIPA at {host} could not be verified.", host=current["hostname"])
    if current["state"] == "waiting":
        return "none", tr("FreeIPA was selected. Waiting for a verified private connection.")
    return "none", tr("FreeIPA is turned off for this fleet.")


# -- accounts of applications (`uses: directory`) ------------------------------------------------

APPS = "integration:directory"  # the provider of what applications are given of the Directory
APP_NAME_LENGTH = 32  # FreeIPA's longest user name by default
APP_RENEW = timedelta(days=60)  # a user's password runs out after 90 days by default


def app_account_name(workload_id: str) -> str:
    """A new name for an application's account: never used before, so that a new account
    never meets the one it replaces (`opstend-<application>-<8 hex digits>`)."""
    import secrets

    stem = f"opstend-{workload_id}"[: APP_NAME_LENGTH - 9].rstrip("-")
    return f"{stem}-{secrets.token_hex(4)}"


HBAC_ALL = "allow_all"  # FreeIPA's rule of a new Directory: everyone, everywhere


async def everyone_may_sign_in(rt: Runtime) -> bool | None:
    """Whether the Directory's rule `allow_all` is on; None when there is no Directory to
    ask. A Directory that cannot be asked raises."""
    connection = _connection(rt)
    if rt.demo or connection is None or selected(rt) == "disabled":
        return None
    ipa = freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem, login=account_login(rt))
    async with asyncio.timeout(25), ipa.signed_in() as call:
        try:
            rule = await call("hbacrule_show", [HBAC_ALL], {})
        except freeipa.Unavailable as exc:
            if freeipa.not_found(exc):
                return False  # the rule was removed
            raise
    flag = rule.get("ipaenabledflag")
    return str(flag[0] if isinstance(flag, list) and flag else flag).lower() == "true"


def _apps_ipa(rt: Runtime, login: tuple[str, str] | None = None) -> freeipa.FreeIPA:
    connection = _connection(rt)
    login = login or account_login(rt)
    if connection is None or login is None:
        raise RuntimeError(tr("OpsTend has no account in the Directory yet."))
    return freeipa.FreeIPA(connection.config(), ca_pem=connection.ca_pem, login=login)


async def app_account(rt: Runtime, name: str, scope: str) -> tuple[str, str, str]:
    """Make an application's account: (its password, its DN, the base DN). With `manage`
    the password FreeIPA marks as expired is replaced at once, so the account can sign in.
    The password is returned to the caller and nowhere else."""
    if rt.demo:
        base = "dc=example,dc=org"
        where = "cn=users,cn=accounts" if scope == "manage" else "cn=sysaccounts,cn=etc"
        return freeipa.new_password(), f"uid={name},{where},{base}", base
    ipa = _apps_ipa(rt)
    async with asyncio.timeout(60), ipa.signed_in() as call:
        base = await freeipa.base_dn(call)
        dn, password = await freeipa.app_account_add(call, name, scope, base)
    if scope == "manage":
        final = freeipa.new_password()
        await ipa.change_password(name, password, final)
        password = final
    return password, dn, base


async def app_account_remove(rt: Runtime, name: str) -> None:
    """Remove an application's account; raises when the Directory cannot be asked now."""
    if rt.demo:
        return
    async with asyncio.timeout(60), _apps_ipa(rt).signed_in() as call:
        await freeipa.app_account_remove(call, name)


async def app_account_works(rt: Runtime, name: str, password: str) -> bool | None:
    """Whether a `manage` account can still sign in: False when FreeIPA refuses it (also
    for a password that ran out), None when the Directory did not answer."""
    if rt.demo:
        return True
    try:
        async with asyncio.timeout(30), _apps_ipa(rt, (name, password)).signed_in():
            return True
    except freeipa.Refused:
        return False
    except (freeipa.Unavailable, httpx.HTTPError, OSError, TimeoutError, RuntimeError):
        return None
