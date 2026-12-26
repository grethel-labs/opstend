"""A client for OpenBao, and for HashiCorp Vault, which speaks the same HTTP API.

Only what OpsTend needs: health and sealing, initialising a new server, AppRole sign-in,
a KV version 2 store for the secrets of applications, and the policies and roles
OpsTend sets up for itself. Every request goes over TLS with the CA that belongs to the
server; tokens are never logged.

The calls are synchronous: secrets are read where the code is synchronous
(`Vault.reveal`). Asynchronous code calls them in a thread (`asyncio.to_thread`), so
that a slow OpenBao never holds up the cluster's own messages.
"""

from __future__ import annotations

import base64
import contextlib
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from opstend.i18n import tr

MOUNT = "opstend"  # KV v2: the secrets of applications live under apps/
POLICY = "opstend"
ROLE = "opstend"
TIMEOUT = 4.0
# Tests put a fake server here.
TRANSPORT: httpx.BaseTransport | None = None


NODE_PREFIX = "opstend-node-"
APP_PREFIX = "opstend-app-"
# What OpsTend's own AppRole may do: the secrets of applications, the access of nodes
# (their certificate roles and policies) and of applications outside OpsTend (their
# AppRoles and policies, see opstend.appaccess) - nothing else.
OPSTEND_RULES = f"""
path "{MOUNT}/data/*" {{ capabilities = ["create", "read", "update", "delete"] }}
path "{MOUNT}/metadata/*" {{ capabilities = ["read", "list", "delete"] }}
path "sys/seal-status" {{ capabilities = ["read"] }}
path "sys/auth" {{ capabilities = ["read"] }}
path "auth/cert/certs/{NODE_PREFIX}*" {{ capabilities = ["create", "read", "update", "delete"] }}
path "auth/cert/certs" {{ capabilities = ["list"] }}
path "sys/policies/acl/{NODE_PREFIX}*" {{ capabilities = ["create", "read", "update", "delete"] }}
path "sys/policies/acl" {{ capabilities = ["list"] }}
path "sys/policies/acl/{APP_PREFIX}*" {{ capabilities = ["create", "read", "update", "delete"] }}
path "auth/approle/role/{APP_PREFIX}*" {{ capabilities = ["create", "read", "update", "delete", "list"] }}
path "auth/approle/role" {{ capabilities = ["list"] }}
"""
# The rights to manage the access of applications (an installation made before them
# gets them once, see opstend.appaccess.upgrade), as OpenBao names its capabilities.
APP_RIGHTS = {
    f"sys/policies/acl/{APP_PREFIX}probe": {"create", "read", "update", "delete"},
    f"auth/approle/role/{APP_PREFIX}probe": {"create", "read", "update", "delete", "list"},
    f"auth/approle/role/{APP_PREFIX}probe/secret-id": {"update", "list"},
    "auth/approle/role": {"list"},
}


class Unavailable(RuntimeError):
    """The server cannot be reached, is sealed, or refused; the text says which."""


class Unreachable(Unavailable):
    """No connection to the server at all (as opposed to a refusal)."""


@dataclass
class Status:
    initialized: bool
    sealed: bool
    progress: int = 0  # unseal shares given so far
    threshold: int = 0
    shares: int = 0
    version: str = ""


@dataclass
class Client:
    address: str
    ca_pem: str
    role_id: str = ""
    secret_id: str = ""
    token: str = ""  # set during setup; otherwise from the AppRole sign-in
    transport: httpx.BaseTransport | None = None
    # A node signs in with its cluster certificate instead (see `as_node`).
    cert: tuple[str, str] | None = None
    node_role: str = ""
    # OpenBao run by OpsTend: `ca_pem` is OpenBao's own certificate (a leaf that signs only
    # itself), and exactly that certificate is trusted, at whatever address OpenBao runs
    # now - after a move or a recovery on another host its address changes, its
    # certificate does not.
    pinned: bool = False
    _expires: float = field(default=0.0, repr=False)
    # Raises while nothing may be stored (`secretstore.client`, `secrets_carry`).
    guard: Callable[[], None] | None = field(default=None, repr=False)

    def ssl_context(self) -> ssl.SSLContext:
        """The TLS settings for this server: its own CA, or the pinned certificate."""
        context = (
            ssl.create_default_context(cadata=self.ca_pem)
            if self.ca_pem
            else ssl.create_default_context()
        )
        # TLS 1.2 at least: your own OpenBao or Vault may not speak 1.3 yet.
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.pinned and self.ca_pem:
            # Only the holder of the pinned certificate's key passes the verification that
            # stays on; the name in it is not what is checked.
            context.check_hostname = False
        if self.cert:
            context.load_cert_chain(*self.cert)
        return context

    def _http(self, timeout: float) -> httpx.Client:
        transport = self.transport or TRANSPORT
        if transport is not None:
            return httpx.Client(base_url=self.address, transport=transport, timeout=timeout)
        return httpx.Client(base_url=self.address, verify=self.ssl_context(), timeout=timeout)

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        auth: bool = True,
        timeout: float = TIMEOUT,
    ) -> dict[str, Any]:
        # Entries and the logins of programs: not while they may still be the backup's.
        if (
            self.guard is not None
            and auth
            and method not in ("GET", "LIST")
            and path.startswith((f"{MOUNT}/", "auth/approle/role", "sys/policies/acl/opstend-app-"))
        ):
            self.guard()

        def send() -> httpx.Response:
            headers = {"X-Vault-Token": self._token()} if auth else {}
            try:
                with self._http(timeout) as http:
                    return http.request(method, f"/v1/{path}", json=body, headers=headers)
            except httpx.HTTPError as exc:
                raise Unreachable(
                    tr("OpenBao cannot be reached ({error})", error=type(exc).__name__)
                ) from exc

        kept = self.token
        response = send()
        # A token kept from before may be of an OpenBao that was restored since: sign in
        # anew once. A refused request did nothing, so it can be sent again.
        if response.status_code == 403 and auth and kept and (self.role_id or self.node_role):
            self.token = ""
            response = send()
        if response.status_code == 503 and "sealed" in response.text:
            if self.guard is not None:  # sealed because it is restored: that is the reason
                self.guard()
            raise Unavailable(tr("OpenBao is sealed"))
        if response.status_code == 404 and method in ("GET", "LIST"):
            raise KeyError(path)
        if response.status_code >= 400:
            errors = "; ".join(response.json().get("errors", [])) if response.content else ""
            raise Unavailable(
                tr(
                    "OpenBao refused {path} ({status}): {errors}",
                    path=path,
                    status=response.status_code,
                    errors=errors,
                )
                if errors
                else tr("OpenBao refused {path} ({status})", path=path, status=response.status_code)
            )
        return response.json() if response.content else {}

    def _token(self) -> str:
        if self.token and (
            not (self.role_id or self.node_role) or self._expires > time.monotonic()
        ):
            return self.token
        if self.node_role:
            answer = self.request("POST", "auth/cert/login", {"name": self.node_role}, auth=False)[
                "auth"
            ]
            self.token = answer["client_token"]
            self._expires = time.monotonic() + max(30, int(answer.get("lease_duration", 600)) - 30)
            return self.token
        if not self.role_id:
            raise Unavailable(tr("no credentials for OpenBao"))
        answer = self.request(
            "POST",
            "auth/approle/login",
            {"role_id": self.role_id, "secret_id": self.secret_id},
            auth=False,
        )["auth"]
        self.token = answer["client_token"]
        self._expires = time.monotonic() + max(30, int(answer.get("lease_duration", 600)) - 30)
        return self.token

    # -- the server --------------------------------------------------------------------

    def status(self) -> Status:
        data = self.request("GET", "sys/seal-status", auth=False)
        return Status(
            initialized=bool(data.get("initialized")),
            sealed=bool(data.get("sealed")),
            progress=int(data.get("progress", 0)),
            threshold=int(data.get("t", 0)),
            shares=int(data.get("n", 0)),
            version=str(data.get("version", "")),
        )

    def initialize(self, shares: int, threshold: int) -> tuple[list[str], str]:
        """A new server: its unseal key shares and its root token."""
        # Making the keys and the storage takes a while; the answer must not be lost.
        data = self.request(
            "POST",
            "sys/init",
            {"secret_shares": shares, "secret_threshold": threshold},
            auth=False,
            timeout=120.0,
        )
        return list(data["keys_base64"]), str(data["root_token"])

    def unseal(self, share: str) -> Status:
        data = self.request("POST", "sys/unseal", {"key": share}, auth=False, timeout=60.0)
        return Status(
            initialized=True,
            sealed=bool(data.get("sealed")),
            progress=int(data.get("progress", 0)),
            threshold=int(data.get("t", 0)),
            shares=int(data.get("n", 0)),
        )

    def active(self) -> bool:
        """Whether the server is unsealed and ready to serve (sys/health answers 200)."""
        try:
            with self._http(TIMEOUT) as http:
                return http.get("/v1/sys/health").status_code == 200
        except httpx.HTTPError:
            return False

    def forget_shares(self) -> None:
        """Start the unseal over (shares given so far are dropped)."""
        self.request("POST", "sys/unseal", {"reset": True}, auth=False)

    def set_up(self) -> tuple[str, str]:
        """With the root token: a KV store and an AppRole for OpsTend alone. Returns
        the AppRole's role id and secret id.
        """
        mounts = self.request("GET", "sys/mounts")
        if f"{MOUNT}/" not in (mounts.get("data") or mounts):
            self.request("POST", f"sys/mounts/{MOUNT}", {"type": "kv", "options": {"version": "2"}})
        self.request("PUT", f"sys/policies/acl/{POLICY}", {"policy": OPSTEND_RULES})
        auths = self.request("GET", "sys/auth")
        if "approle/" not in (auths.get("data") or auths):
            self.request("POST", "sys/auth/approle", {"type": "approle"})
        self.request(
            "POST",
            f"auth/approle/role/{ROLE}",
            {"token_policies": [POLICY], "token_ttl": "1h", "token_max_ttl": "4h",
             "secret_id_num_uses": 0, "secret_id_ttl": 0},
        )  # fmt: skip
        if "cert/" not in (auths.get("data") or auths):
            self.request("POST", "sys/auth/cert", {"type": "cert"})
        role_id = self.request("GET", f"auth/approle/role/{ROLE}/role-id")["data"]["role_id"]
        secret_id = self.request("POST", f"auth/approle/role/{ROLE}/secret-id")["data"]["secret_id"]
        return str(role_id), str(secret_id)

    def revoke_self(self) -> None:
        """Give up the token in use (the root token after setup)."""
        self.request("POST", "auth/token/revoke-self")
        self.token = ""

    # -- secrets of applications -------------------------------------------------------

    def read(self, path: str) -> str:
        data = self.request("GET", f"{MOUNT}/data/{path}")
        return str(data["data"]["data"]["value"])

    def exists(self, path: str) -> bool:
        """Whether a secret is there - from its metadata, without reading its value."""
        try:
            self.request("GET", f"{MOUNT}/metadata/{path}")
        except KeyError:
            return False
        return True

    def write(self, path: str, value: str) -> int:
        data = self.request("POST", f"{MOUNT}/data/{path}", {"data": {"value": value}})
        return int(data.get("data", {}).get("version", 0))

    def metadata(self, path: str) -> dict[str, Any]:
        """Times and versions of an entry, without its value; KeyError when there is none."""
        data: dict[str, Any] = self.request("GET", f"{MOUNT}/metadata/{path}")["data"]
        return data

    def delete(self, path: str) -> None:
        """Every version, and the metadata: the secret is gone."""
        with contextlib.suppress(KeyError):
            self.request("DELETE", f"{MOUNT}/metadata/{path}")

    def listing(self, path: str) -> list[str]:
        try:
            data = self.request("LIST", f"{MOUNT}/metadata/{path}")
        except KeyError:
            return []
        return [str(k) for k in data.get("data", {}).get("keys", [])]

    def fields(self, path: str) -> tuple[dict[str, str], int]:
        """Every field of an entry and its version; KeyError when there is none."""
        data = self.request("GET", f"{MOUNT}/data/{path}")["data"]
        version = int((data.get("metadata") or {}).get("version", 0))
        return {str(k): str(v) for k, v in (data.get("data") or {}).items()}, version

    def write_fields(self, path: str, data: dict[str, str], cas: int) -> int:
        """Write an entry only if it is still at version `cas` (0: it is new)."""
        body = {"options": {"cas": cas}, "data": data}
        return int(
            self.request("POST", f"{MOUNT}/data/{path}", body).get("data", {}).get("version", 0)
        )

    def tree(self, path: str) -> list[str]:
        """Every entry below `path` (ending in /), as paths relative to it."""
        out: list[str] = []
        todo = [""]
        while todo:
            here = todo.pop(0)
            for key in self.listing(path + here):
                (todo if key.endswith("/") else out).append(here + key)
        return sorted(out)

    # -- rights, policies and AppRoles --------------------------------------------------

    def capabilities(self, paths: list[str]) -> dict[str, set[str]]:
        """What the token in use may do on each path (OpenBao's default policy lets
        every token ask this about itself).
        """
        data = self.request("POST", "sys/capabilities-self", {"paths": paths})
        found = data.get("data") or data
        return {p: {str(c) for c in found.get(p) or []} for p in paths}

    def policy(self, name: str) -> str:
        data = self.request("GET", f"sys/policies/acl/{name}")
        return str((data.get("data") or data).get("policy", ""))

    def put_policy(self, name: str, rules: str) -> None:
        self.request("PUT", f"sys/policies/acl/{name}", {"policy": rules})

    def put_role(self, role: str, settings: dict[str, Any]) -> None:
        self.request("POST", f"auth/approle/role/{role}", settings)

    def read_role_id(self, role: str) -> str:
        return str(self.request("GET", f"auth/approle/role/{role}/role-id")["data"]["role_id"])

    def new_secret_id(self, role: str) -> tuple[str, str]:
        """A new secret ID of an AppRole, and its accessor."""
        data = self.request("POST", f"auth/approle/role/{role}/secret-id")["data"]
        return str(data["secret_id"]), str(data.get("secret_id_accessor", ""))

    def secret_id_accessors(self, role: str) -> list[str]:
        try:
            data = self.request("LIST", f"auth/approle/role/{role}/secret-id")
        except KeyError:
            return []
        return [str(k) for k in data.get("data", {}).get("keys", [])]

    def destroy_secret_id(self, role: str, accessor: str) -> None:
        self.request("POST", f"auth/approle/role/{role}/secret-id-accessor/destroy",
                     {"secret_id_accessor": accessor})  # fmt: skip

    def forget_role(self, role: str) -> None:
        """The AppRole and the policy of the same name; whatever of them is there."""
        with contextlib.suppress(KeyError):
            self.request("DELETE", f"auth/approle/role/{role}")
        with contextlib.suppress(KeyError):
            self.request("DELETE", f"sys/policies/acl/{role}")

    def roles(self) -> list[str]:
        try:
            data = self.request("LIST", "auth/approle/role")
        except KeyError:
            return []
        return [str(k) for k in data.get("data", {}).get("keys", [])]

    # -- a root token, once (generate-root with a one-time password) ---------------------

    def root_attempt(self) -> dict[str, Any]:
        return self.request("GET", "sys/generate-root/attempt", auth=False)

    def start_root(self) -> tuple[str, str]:
        """Start generating a root token: its nonce and the one-time password."""
        data = self.request("PUT", "sys/generate-root/attempt", {}, auth=False)
        return str(data["nonce"]), str(data["otp"])

    def give_root_share(self, share: str, nonce: str) -> dict[str, Any]:
        return self.request("PUT", "sys/generate-root/update", {"key": share, "nonce": nonce},
                            auth=False, timeout=60.0)  # fmt: skip

    def cancel_root(self) -> None:
        self.request("DELETE", "sys/generate-root/attempt", auth=False)

    # -- access of nodes ---------------------------------------------------------------

    def set_node(self, node_id: str, ca_pem: str, rules: str) -> None:
        """A node signs in with its cluster certificate and may do what `rules` say."""
        name = NODE_PREFIX + node_id
        self.request("PUT", f"sys/policies/acl/{name}", {"policy": rules})
        self.request(
            "POST",
            f"auth/cert/certs/{name}",
            {"certificate": ca_pem, "allowed_common_names": [node_id],
             "token_policies": [name], "token_ttl": "15m", "token_max_ttl": "1h"},
        )  # fmt: skip

    def forget_node(self, node_id: str) -> None:
        name = NODE_PREFIX + node_id
        with contextlib.suppress(KeyError):
            self.request("DELETE", f"auth/cert/certs/{name}")
        with contextlib.suppress(KeyError):
            self.request("DELETE", f"sys/policies/acl/{name}")

    def nodes(self) -> list[str]:
        try:
            data = self.request("LIST", "auth/cert/certs")
        except KeyError:
            return []
        keys = data.get("data", {}).get("keys", [])
        return [str(k).removeprefix(NODE_PREFIX) for k in keys if str(k).startswith(NODE_PREFIX)]


def decode_root(encoded: str, otp: str) -> str:
    """The token of a finished generate-root: base64 (without padding), XOR with the
    one-time password OpenBao gave when the attempt started.
    """
    raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4))
    if len(raw) != len(otp):
        raise Unavailable(tr("OpenBao gave back a token OpsTend cannot read."))
    return bytes(a ^ b for a, b in zip(raw, otp.encode(), strict=True)).decode()


def as_node(
    address: str, ca_pem: str, node_id: str, cert: str, key: str, pinned: bool = False
) -> Client:
    """OpenBao, signed in as one node with its cluster certificate."""
    return Client(address, ca_pem, cert=(cert, key), node_role=NODE_PREFIX + node_id, pinned=pinned)


def node_rules(read: list[str], write: list[str], deny: list[str] | None = None) -> str:
    """The policy of a node: paths under the KV mount it may read, and read and change.
    `deny`: areas it never reaches, also inside a wider area it was given (OpenBao lets a
    deny win over every other rule); an area `x/` denies the entry `x` and all below it.
    """
    out = []
    for prefix in sorted(set(read) - set(write)):
        out.append(f'path "{MOUNT}/data/{prefix}*" {{ capabilities = ["read"] }}')
    for prefix in sorted(set(write)):
        out.append(
            f'path "{MOUNT}/data/{prefix}*" '
            '{ capabilities = ["create", "read", "update", "delete"] }'
        )
    if out:
        for area in sorted(set(deny or [])):
            for path in (area.rstrip("/"), f"{area}*"):
                out.append(f'path "{MOUNT}/data/{path}" {{ capabilities = ["deny"] }}')
    return "\n".join(out) or "# nothing"
