"""A pinned FreeIPA JSON-RPC connection for an OpsTend fleet.

It reads bounded inventory counts, and it makes OpsTend's own account once: an
administrator's login, used for that only, makes the role `OpsTend` with the privileges
OpsTend needs and the user `opstend`, whose password only OpsTend knows. FreeIPA marks a
password set by an administrator as expired, so the account replaces it at once.
"""

from __future__ import annotations

import hashlib
import secrets
import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import httpx

from opstend.config import DirectoryConfig, read_secret

READS = ("user_find", "group_find", "dnszone_find", "host_find", "cert_find")
ROLE = "OpsTend"
ACCOUNT = "opstend"
REQUEST_SECONDS = 5  # how long one request may take
# What OpsTend does in the Directory: names in its DNS, hosts and their enrollment,
# people and groups.
PRIVILEGES = (
    "DNS Administrators",
    "Host Administrators",
    "Host Enrollment",
    "Group Administrators",
    "User Administrators",
)
# FreeIPA 4.13 and later: OpsTend makes the system accounts that applications read the
# Directory with (`uses: directory`). An older FreeIPA has no such privilege.
SYSTEM_ACCOUNTS = "System Accounts Administrators"
# Applications that manage people and groups (`uses: directory`, scope `manage`) get a
# user of their own in this group; its role is made once with the administrator's login,
# because OpsTend's account may not make roles (that would let it raise its own rights).
APPS_GROUP = "opstend-applications"
APPS_ROLE = "OpsTend applications"
APPS_PRIVILEGE = "OpsTend applications: read DNS"
# A machine that joins gets a host entry with a one-time password, and leaves by removing
# it. FreeIPA's *Host Administrators* would also let an application change every host
# (keytabs, SSH keys, delegation), and *Host Enrollment* has neither "Add Hosts" nor
# "Remove Hosts" (FreeIPA's own default_privileges), so the role holds a privilege of its own
# with exactly these three permissions.
APPS_HOSTS_PRIVILEGE = "OpsTend applications: add and remove hosts"
HOST_PERMISSIONS = (
    "System: Add Hosts",
    "System: Remove Hosts",
    "System: Manage Host Enrollment Password",
)
APPS_PRIVILEGES = (
    "User Administrators",
    "Group Administrators",
    APPS_PRIVILEGE,
    APPS_HOSTS_PRIVILEGE,
)
READ_DNS = "System: Read DNS Entries"  # hosts are readable by every account anyway
# People who may use the fleet's AI models with API keys of their own (see opstend.ai_keys).
AI_GROUP = "ai"
AI_GROUP_DESCRIPTION = "People who may use the fleet's AI models with API keys of their own"


class Unavailable(RuntimeError):
    """The endpoint did not confirm the requested state."""


class Refused(Unavailable):
    """FreeIPA refused the sign-in."""


Call = Callable[[str, list[Any], dict[str, Any]], Awaitable[Any]]


def not_found(exc: Unavailable) -> bool:
    return ": NotFound:" in str(exc)


def new_password() -> str:
    # Letters and digits only: FreeIPA's default policy accepts it, and no form encoding
    # or shell ever has to quote it.
    return secrets.token_urlsafe(32).replace("-", "a").replace("_", "b")


def authority(pem: str, expected: str) -> ssl.SSLContext:
    if (
        pem.count("-----BEGIN CERTIFICATE-----") != 1
        or pem.count("-----END CERTIFICATE-----") != 1
        or hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest() != expected
    ):
        raise Unavailable
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=pem)
    return context


class FreeIPA:
    def __init__(
        self,
        config: DirectoryConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ca_pem: str | None = None,
        login: tuple[str, str] | None = None,
    ) -> None:
        self.config = config
        self.transport = transport
        self.ca_pem = ca_pem
        self.login = login
        self.origin = f"https://{config.hostname}"
        self.peer = f"https://{config.address}"

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[httpx.AsyncClient]:
        """A client that talks only to the private address, with the pinned CA, after
        checking that the server hands out that same CA."""
        config = self.config
        pem = self.ca_pem
        if pem is None:
            with Path(config.ca_file).open(encoding="ascii") as source:
                pem = source.read(32769)
        context = authority(pem, config.ca_sha256)
        async with httpx.AsyncClient(
            base_url=self.peer,
            headers={"Host": config.hostname, "Referer": f"{self.origin}/ipa"},
            verify=context,
            transport=self.transport,
            timeout=REQUEST_SECONDS,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = await self._request(client, "GET", "/ipa/config/ca.crt")
            authority(response.text, config.ca_sha256)
            yield client

    async def _sign_in(self, client: httpx.AsyncClient, user: str, password: str) -> None:
        try:
            await self._request(
                client, "POST", "/ipa/session/login_password",
                data={"user": user, "password": password},
            )  # fmt: skip
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 401:
                raise Refused from None
            raise

    def _reader(self) -> tuple[str, str] | None:
        if self.login is not None:
            return self.login
        if self.config.username is None:
            return None
        password = read_secret(self.config.password_file)
        if not password:
            raise Unavailable
        return self.config.username, password

    @asynccontextmanager
    async def signed_in(self) -> AsyncIterator[Call]:
        """A session as OpsTend's account (or the configured reader): `call(method, args,
        options)` returns the JSON-RPC answer and raises `Unavailable` (with the error's
        name, such as NotFound) when FreeIPA reports an error."""
        async with self._client() as client:
            reader = self._reader()
            if reader is None:
                raise Unavailable("no account")
            await self._sign_in(client, *reader)

            async def call(method: str, args: list[Any], options: dict[str, Any]) -> Any:
                return (await self._call(client, method, args, options)).get("result")

            try:
                yield call
            finally:
                with suppress(httpx.HTTPError):
                    await self._rpc(client, "session_logout", {})

    async def observe(self) -> dict[str, Any]:
        """Verify the private IP, TLS hostname, and CA; read bounded inventory if delegated."""
        async with self._client() as client:
            reader = self._reader()
            if reader is None:
                return {"checks": {}}
            await self._sign_in(client, *reader)
            try:
                checks: dict[str, int | None] = {}
                for method in READS:
                    checks[method] = await self._count(client, method)
                return {"checks": checks}
            finally:
                with suppress(httpx.HTTPError):
                    await self._rpc(client, "session_logout", {})

    async def ensure_account(self, admin: str, admin_password: str) -> str:
        """Make (or renew) OpsTend's role and account with an administrator's login, which
        is used for nothing else. Returns the account's new password."""
        first = new_password()
        async with self._client() as client:
            await self._sign_in(client, admin, admin_password)
            try:
                if not await self._exists(client, "role_show", ROLE):
                    await self._call(client, "role_add", [ROLE], {
                        "description": "OpsTend: names in DNS, hosts, people and groups",
                    })  # fmt: skip
                await self._call(
                    client, "role_add_privilege", [ROLE], {"privilege": list(PRIVILEGES)}
                )
                if await self._exists(client, "user_show", ACCOUNT):
                    await self._call(client, "user_mod", [ACCOUNT], {"userpassword": first})
                else:
                    await self._call(client, "user_add", [ACCOUNT], {
                        "givenname": "OpsTend", "sn": "Service", "userpassword": first,
                    })  # fmt: skip
                await self._call(client, "role_add_member", [ROLE], {"user": [ACCOUNT]})
                await ensure_group(
                    lambda m, a, o: self._call(client, m, a, o), AI_GROUP, AI_GROUP_DESCRIPTION
                )
                await self._applications(client)
            finally:
                with suppress(httpx.HTTPError):
                    await self._rpc(client, "session_logout", {})
        password = new_password()
        await self.change_password(ACCOUNT, first, password)
        return password

    async def _applications(self, client: httpx.AsyncClient) -> None:
        """What OpsTend needs to give applications accounts of their own: the right to
        make system accounts, and the group and role of applications that manage people."""
        with suppress(Unavailable):  # FreeIPA before 4.13: no system accounts
            await self._call(client, "role_add_privilege", [ROLE], {"privilege": [SYSTEM_ACCOUNTS]})
        if not await self._exists(client, "privilege_show", APPS_PRIVILEGE):
            await self._call(client, "privilege_add", [APPS_PRIVILEGE], {
                "description": "OpsTend: applications read names in DNS",
            })  # fmt: skip
        await self._call(
            client, "privilege_add_permission", [APPS_PRIVILEGE], {"permission": [READ_DNS]}
        )
        if not await self._exists(client, "privilege_show", APPS_HOSTS_PRIVILEGE):
            await self._call(client, "privilege_add", [APPS_HOSTS_PRIVILEGE], {
                "description": "OpsTend: applications add and remove the hosts that join",
            })  # fmt: skip
        await self._call(client, "privilege_add_permission", [APPS_HOSTS_PRIVILEGE], {
            "permission": list(HOST_PERMISSIONS),
        })  # fmt: skip
        if not await self._exists(client, "role_show", APPS_ROLE):
            await self._call(client, "role_add", [APPS_ROLE], {
                "description": "OpsTend: applications that manage people and groups",
            })  # fmt: skip
        await self._call(
            client, "role_add_privilege", [APPS_ROLE], {"privilege": list(APPS_PRIVILEGES)}
        )
        if not await self._exists(client, "group_show", APPS_GROUP):
            await self._call(client, "group_add", [APPS_GROUP], {
                "description": "Applications that OpsTend lets manage people and groups",
                "nonposix": True,
            })  # fmt: skip
        await self._call(client, "role_add_member", [APPS_ROLE], {"group": [APPS_GROUP]})

    async def change_password(self, user: str, old: str, new: str) -> None:
        """Replace a user's password with the old one; also ends the expiry FreeIPA puts on
        a password an administrator set."""
        async with self._client() as client:
            response = await self._request(
                client, "POST", "/ipa/session/change_password",
                data={"user": user, "old_password": old, "new_password": new},
            )  # fmt: skip
            if response.headers.get("X-IPA-Pwchange-Result") != "ok":
                raise Unavailable(response.headers.get("X-IPA-Pwchange-Policy-Error") or "")

    async def _call(
        self, client: httpx.AsyncClient, method: str, args: list[Any], options: dict[str, Any]
    ) -> dict[str, Any]:
        response = await self._request(
            client, "POST", "/ipa/session/json",
            headers={"Accept": "application/json"},
            json={"method": method, "params": [args, options], "id": 0},
        )  # fmt: skip
        data = response.json()
        if not isinstance(data, dict):
            raise Unavailable(method)
        if data.get("error"):
            error = data["error"] if isinstance(data["error"], dict) else {}
            raise Unavailable(f"{method}: {error.get('name')}: {str(error.get('message'))[:200]}")
        return data

    async def _exists(self, client: httpx.AsyncClient, method: str, name: str) -> bool:
        try:
            await self._call(client, method, [name], {})
            return True
        except Unavailable as exc:
            if not_found(exc):
                return False
            raise

    async def _request(
        self, client: httpx.AsyncClient, verb: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        if path in ("/ipa/session/login_password", "/ipa/session/change_password"):
            kwargs.setdefault("headers", {"Accept": "text/plain"})
        response = await client.request(
            verb, path, extensions={"sni_hostname": self.config.hostname}, **kwargs
        )
        response.raise_for_status()
        return response

    async def _rpc(
        self, client: httpx.AsyncClient, method: str, options: dict[str, Any]
    ) -> httpx.Response:
        return await self._request(
            client,
            "POST",
            "/ipa/session/json",
            headers={"Accept": "application/json"},
            json={"method": method, "params": [[], options], "id": 0},
        )

    async def _count(self, client: httpx.AsyncClient, method: str) -> int | None:
        # Keep each query bounded. A truncated or unauthorized result supplies no count.
        response = await self._rpc(client, method, {"sizelimit": 1000, "pkey_only": True})
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            return None
        result = data.get("result")
        if not isinstance(result, dict) or result.get("truncated") is not False:
            return None
        count = result.get("count")
        return count if type(count) is int and 0 <= count <= 1000 else None


async def base_dn(call: Call) -> str:
    """The Directory's base DN, such as dc=example,dc=org."""
    env = ((await call("env", ["basedn", "domain"], {})) or {}).get("result") or {}
    found = str(env.get("basedn") or "")
    if not found and env.get("domain"):
        found = ",".join(f"dc={part}" for part in str(env["domain"]).split("."))
    if not found:
        raise Unavailable("the Directory did not say its base DN")
    return found


async def ensure_group(call: Call, name: str, description: str) -> bool:
    """Make the group when it is missing; True when it was made now. A group that is
    there is left as it is, whoever made it."""
    try:
        await call("group_show", [name], {})
        return False
    except Unavailable as exc:
        if not not_found(exc):
            raise
    try:
        await call("group_add", [name], {"description": description})
    except Unavailable as exc:
        if ": DuplicateEntry:" not in str(exc):
            raise
        # Another administrator may have made it after our first read.
        await call("group_show", [name], {})
        return False
    return True


async def app_account_add(call: Call, name: str, scope: str, base: str) -> tuple[str, str]:
    """An account of an application: (its DN, the password it was given). `read`: a system
    account, which can read what every signed-in account reads and has no expiry.
    `manage`: a user in the group of applications; FreeIPA marks its password as expired,
    so the caller replaces it before the application uses it (`change_password`)."""
    if scope == "manage":
        # user_add knows no description; the name "OpsTend <name>" and the group of
        # applications say what it is.
        made = await call("user_add", [name], {"givenname": "OpsTend", "sn": name, "random": True})
        dn = f"uid={name},cn=users,cn=accounts,{base}"
    else:
        made = await call("sysaccount_add", [name], {
            "random": True, "description": "An application that OpsTend runs",
        })  # fmt: skip
        dn = f"uid={name},cn=sysaccounts,cn=etc,{base}"
    password = ((made or {}).get("result") or {}).get("randompassword")
    if not isinstance(password, str) or not password:
        raise Unavailable("the Directory gave no password")
    if scope == "manage":
        await call("group_add_member", [APPS_GROUP], {"user": [name]})
    return dn, password


async def app_account_remove(call: Call, name: str) -> None:
    """Remove an application's account, whichever kind it is; one that is not there is
    fine (names are never used twice). Each kind is looked up first: FreeIPA refuses to
    delete a system account that is not there for lack of access, not as not found."""
    for kind in ("sysaccount", "user"):
        try:
            await call(f"{kind}_show", [name], {})
        except Unavailable as exc:
            # A FreeIPA before 4.13 does not know system accounts: none was made there.
            if not_found(exc) or ": CommandError:" in str(exc):
                continue
            raise
        try:
            await call(f"{kind}_del", [name], {})
        except Unavailable as exc:
            if not not_found(exc):  # gone meanwhile is fine
                raise
        return


async def host_password(call: Call, fqdn: str) -> str:
    """A one-time password to enroll the host `fqdn`, through `signed_in`'s call. The host
    entry is made when missing (without a DNS record: OpsTend's names come from the DNS
    job); a host that was enrolled before loses its old key first."""
    try:
        found = await call("host_show", [fqdn], {})
    except Unavailable as exc:
        if not not_found(exc):
            raise
        found = None
    if found is None:
        made = await call("host_add", [fqdn], {
            "force": True, "random": True, "description": "Enrolled by OpsTend",
        })  # fmt: skip
    else:
        if (found.get("result") or {}).get("has_keytab"):
            await call("host_disable", [fqdn], {})
        made = await call("host_mod", [fqdn], {"random": True})
    password = ((made or {}).get("result") or {}).get("randompassword")
    if not isinstance(password, str) or not password:
        raise Unavailable("the Directory gave no one-time password")
    return password


async def host_enrolled(call: Call, fqdn: str) -> bool | None:
    """Whether the host has a key in the Directory; None when there is no such host."""
    try:
        found = await call("host_show", [fqdn], {})
    except Unavailable as exc:
        if not_found(exc):
            return None
        raise
    return bool(((found or {}).get("result") or {}).get("has_keytab"))


async def host_remove(call: Call, fqdn: str) -> None:
    """Remove the host entry (and its key); a host that is not there is fine."""
    try:
        await call("host_del", [fqdn], {})
    except Unavailable as exc:
        if not not_found(exc):
            raise
