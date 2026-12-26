"""A fake OpenBao for the access of applications (see test_app_access.py): FakeBao of
test_openbao, plus policies checked for OpsTend and applications, AppRoles with secret
IDs, entries with several fields, and generate-root - which, as OpenBao 2.5.3 and newer,
answers only on its local socket (`socket()`), never on the network listener.
"""

import base64
import contextlib
import ipaddress
import json

import httpx

from opstend import openbao, openbao_rights, secretstore
from opstend.adapters.runner import Result
from opstend.agent import check as agent_check
from opstend.config import Config
from opstend.runtime import FEATURES, Runtime
from test_openbao import FakeBao, managed
from wired import followed

# OpsTend's policy as installations made before this feature have it.
OLD_RULES = """
path "opstend/data/*" { capabilities = ["create", "read", "update", "delete"] }
path "opstend/metadata/*" { capabilities = ["read", "list", "delete"] }
path "sys/seal-status" { capabilities = ["read"] }
path "sys/policies/acl/opstend-node-*" { capabilities = ["create", "read", "update", "delete"] }
"""


def allowed(rules: str, path: str) -> set[str]:
    """What a policy text allows on a path: exact paths, or a prefix ending in `*`."""
    caps: set[str] = set()
    for line in rules.splitlines():
        if not line.strip().startswith("path"):
            continue
        pattern = line.split('"')[1]
        if (pattern.endswith("*") and path.startswith(pattern[:-1])) or pattern == path:
            caps |= set(json.loads(line.split("capabilities =")[1].split("}")[0]))
    return caps


class AppBao(FakeBao):
    """FakeBao, plus: policies checked for OpsTend and applications, AppRoles of
    applications with secret IDs, KV entries with several fields, generate-root.
    """

    def __init__(self):
        super().__init__()
        self.app_roles: dict[str, dict] = {}
        self.secret_ids: dict[str, dict[str, str]] = {}  # role -> accessor -> secret id
        self.data: dict[str, dict] = {}  # KV path -> {"data": {...}, "version": n}
        self.attempt: dict | None = None
        self.root_tokens: set[str] = set()
        self.fail_policy_write = False
        self.fail_revoke = False
        self.issued = 0
        self.ever_root: list[str] = []  # every root token it handed out
        self.socket_requests: list[tuple[str, str]] = []
        self.seen_from = "10.20.0.7"  # the address a sign-in arrives from

    def socket(self) -> httpx.MockTransport:
        """OpenBao's local socket (the listener only root on its host reaches)."""
        return httpx.MockTransport(lambda request: self(request, via_socket=True))

    def policies_of(self, token):
        held = self.tokens.get(token)
        if held == "root":
            return None  # everything
        names = [held] if isinstance(held, str) else list(held or [])
        return "\n".join(self.policies.get(n, "") for n in names)

    def may(self, token, path, cap):
        rules = self.policies_of(token)
        return rules is None or cap in allowed(rules, path)

    def __call__(self, request, via_socket=False):
        path = request.url.path.removeprefix("/v1/")
        body = json.loads(request.content) if request.content else {}
        token = request.headers.get("x-vault-token")
        method = request.method

        def ok(data=None, status=200):
            self.requests.append((method, path))
            return httpx.Response(status, json=data if data is not None else {})

        def denied():
            return ok({"errors": ["permission denied"]}, 403)

        if via_socket:
            self.socket_requests.append((method, path))
        if path.startswith("sys/generate-root/"):
            if not via_socket:
                # disable_unauthed_generate_root_endpoints, the default since 2.5.3
                return ok({"errors": ["unsupported operation"]}, 405)
            return self.generate_root(path, method, body, ok)
        if self.sealed or path in ("sys/seal-status", "sys/health", "sys/init", "sys/unseal"):
            return super().__call__(request)
        if path == "auth/approle/login" and body.get("role_id", "").startswith("rid-"):
            name = body["role_id"].removeprefix("rid-")
            ids = self.secret_ids.get(name, {})
            if body.get("secret_id") not in ids.values():
                return ok({"errors": ["invalid role or secret ID"]}, 400)
            bound = self.app_roles[name].get("token_bound_cidrs")
            seen = ipaddress.ip_address(self.seen_from)
            if bound and not any(seen in ipaddress.ip_network(n) for n in bound):
                said = f'source address "{seen}" unauthorized by CIDR restrictions on the role'
                return ok({"errors": [said]}, 400)
            self.issued += 1
            new = f"apptoken-{self.issued}"
            self.tokens[new] = self.app_roles[name]["token_policies"]
            return ok({"auth": {"client_token": new, "lease_duration": 900}})
        if token not in self.tokens or str(token).startswith("node:"):
            return super().__call__(request)
        if path == "sys/capabilities-self":
            rules = self.policies_of(token)
            answer = {
                p: (["root"] if rules is None else sorted(allowed(rules, p)) or ["deny"])
                for p in body["paths"]
            }
            return ok({**answer, "data": answer})
        if path == "auth/token/revoke-self":
            if self.fail_revoke and token in self.root_tokens:
                return ok({"errors": ["internal error"]}, 500)
            self.root_tokens.discard(token)
            return super().__call__(request)
        if path.startswith("sys/policies/acl/"):
            name = path.removeprefix("sys/policies/acl/")
            if name.startswith("opstend-app-") or name == "opstend":
                cap = {"GET": "read", "PUT": "update", "DELETE": "delete"}[method]
                if not self.may(token, path, cap):
                    return denied()
                if method == "GET":
                    if name not in self.policies:
                        return ok(status=404)
                    return ok({"data": {"name": name, "policy": self.policies[name]}})
                if method == "PUT" and self.fail_policy_write and name == "opstend":
                    return ok({"errors": ["storage is full"]}, 500)
        if path == "auth/approle/role" and method == "LIST":
            if not self.may(token, path, "list"):
                return denied()
            keys = sorted(["opstend", *(f"opstend-app-{n}" for n in self.app_roles)])
            return ok({"data": {"keys": keys}})
        if path.startswith("auth/approle/role/opstend-app-"):
            return self.app_role(token, path, method, body, ok, denied)
        if path.startswith(("opstend/data/", "opstend/metadata/")):
            return self.kv_fields(token, path, method, body, ok, denied)
        return super().__call__(request)

    def app_role(self, token, path, method, body, ok, denied):
        rest = path.removeprefix("auth/approle/role/opstend-app-")
        name, _, sub = rest.partition("/")
        cap = {"GET": "read", "POST": "update", "DELETE": "delete", "LIST": "list"}[method]
        if not self.may(token, path, cap):
            return denied()
        if not sub:
            if method == "DELETE":
                self.app_roles.pop(name, None)
                self.secret_ids.pop(name, None)
                return ok(status=204)
            if method == "GET":
                return (
                    ok({"data": self.app_roles[name]}) if name in self.app_roles else ok(status=404)
                )
            self.app_roles[name] = body
            return ok(status=204)
        if name not in self.app_roles:
            return ok(status=404) if method in ("GET", "LIST") else ok({"errors": ["no role"]}, 400)
        if sub == "role-id":
            return ok({"data": {"role_id": f"rid-{name}"}})
        if sub == "secret-id" and method == "LIST":
            keys = sorted(self.secret_ids.get(name, {}))
            return ok({"data": {"keys": keys}}) if keys else ok(status=404)
        if sub == "secret-id":
            self.issued += 1
            accessor, secret = f"acc-{self.issued}", f"sid-{name}-{self.issued}"
            self.secret_ids.setdefault(name, {})[accessor] = secret
            ttl = self.app_roles[name].get("secret_id_ttl", 0)
            return ok({"data": {"secret_id": secret, "secret_id_accessor": accessor,
                                "secret_id_ttl": ttl}})  # fmt: skip
        if sub == "secret-id-accessor/destroy":
            self.secret_ids.get(name, {}).pop(body["secret_id_accessor"], None)
            return ok(status=204)
        return ok({"errors": [f"unknown {path}"]}, 404)

    def kv_fields(self, token, path, method, body, ok, denied):
        kind, _, key = path.removeprefix("opstend/").partition("/")
        cap = {"GET": "read", "POST": "create", "PUT": "update", "DELETE": "delete",
               "LIST": "list"}[method]  # fmt: skip
        if not self.may(token, path, cap):
            return denied()
        if kind == "metadata" and method == "LIST":
            children = sorted({
                k.removeprefix(key).split("/")[0] + ("/" if "/" in k.removeprefix(key) else "")
                for k in self.data if k.startswith(key)
            })  # fmt: skip
            return ok({"data": {"keys": children}}) if children else ok(status=404)
        if kind == "metadata" and method == "DELETE":
            self.data.pop(key, None)
            self.kv.pop(key, None)
            return ok(status=204)
        if kind == "metadata":
            if key not in self.data:
                return ok(status=404)
            entry, long_ago = self.data[key], "2000-01-01T00:00:00Z"
            return ok({"data": {
                "current_version": entry["version"],
                "created_time": entry.get("created", long_ago),
                "updated_time": entry.get("updated", long_ago),
                "versions": {str(entry["version"]): {"deletion_time": "", "destroyed": False}},
            }})  # fmt: skip
        if method == "POST":
            found = self.data.get(key)
            cas = (body.get("options") or {}).get("cas")
            if cas is not None and cas != (found["version"] if found else 0):
                return ok({"errors": ["check-and-set parameter did not match"]}, 400)
            version = (found["version"] if found else 0) + 1
            self.data[key] = {"data": dict(body["data"]), "version": version}
            if "value" in body["data"]:
                self.kv[key] = body["data"]["value"]
            return ok({"data": {"version": version}})
        if key not in self.data:
            return ok(status=404)
        entry = self.data[key]
        return ok({"data": {"data": entry["data"], "metadata": {"version": entry["version"]}}})

    def generate_root(self, path, method, body, ok):
        if path == "sys/generate-root/attempt":
            if method == "GET":
                a = self.attempt or {}
                return ok({"started": bool(a), "nonce": a.get("nonce", ""),
                           "progress": len(a.get("given", [])), "required": self.threshold,
                           "complete": False})  # fmt: skip
            if method == "DELETE":
                self.attempt = None
                return ok(status=204)
            if self.attempt:
                return ok({"errors": ["root generation already in progress"]}, 400)
            otp = "o" * 28
            self.attempt = {"nonce": "nonce-1", "otp": otp, "given": []}
            return ok({"started": True, "nonce": "nonce-1", "otp": otp, "otp_length": 28,
                       "progress": 0, "required": self.threshold, "complete": False})  # fmt: skip
        if path == "sys/generate-root/update":
            a = self.attempt
            if not a or body.get("nonce") != a["nonce"]:
                return ok({"errors": ["no root generation in progress"]}, 400)
            if body["key"] not in self.shares:
                return ok({"errors": ["invalid key"]}, 400)
            if body["key"] not in a["given"]:
                a["given"].append(body["key"])
            if len(a["given"]) < self.threshold:
                return ok({"started": True, "nonce": a["nonce"], "progress": len(a["given"]),
                           "required": self.threshold, "complete": False})  # fmt: skip
            root = f"s.root{len(self.root_tokens) + 1:024d}"[:28]
            self.tokens[root] = "root"
            self.root_tokens.add(root)
            self.ever_root.append(root)
            encoded = bytes(x ^ y for x, y in zip(root.encode(), a["otp"].encode(), strict=True))
            self.attempt = None
            return ok({"started": True, "complete": True, "progress": self.threshold,
                       "required": self.threshold,
                       "encoded_token": base64.b64encode(encoded).decode().rstrip("=")})  # fmt: skip
        return ok({"errors": [f"unknown {path}"]}, 404)


def real_runtime(data_dir=None) -> Runtime:
    """The demo's data as a real system without OpenBao (as test_openbao's `rt`), and
    without the demo's access. `data_dir`: where the web app keeps its sessions.
    """
    config = Config(data_dir=str(data_dir)) if data_dir else Config()
    runtime = Runtime(config, demo=True, demo_delay=0.0)
    runtime.store.delete("workload", "openbao")
    for kind in ("app_access", "app_value"):
        for doc in runtime.store.list(kind):
            runtime.store.delete(kind, doc["id"])
    runtime.demo = False
    for node in runtime.store.list("node"):
        runtime.store.put("node", node["id"], {**node, "features": [*FEATURES]})
    runtime.store.apply({"op": "put", "kind": "user", "id": "ada",
                         "data": {"id": "ada", "username": "ada", "role": "admin"}})  # fmt: skip

    async def write(command):
        runtime.store.apply(followed(command))  # as the other nodes receive it

    runtime.write = write
    return runtime


FORWARDER = "10.89.0.3"


class ForwarderHost:
    """OpenBao's host, as far as a question about its forwarder goes."""

    def __init__(self):
        self.calls: list[list[str]] = []
        self.answers = True

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        agent_check(argv)  # what the agent would refuse fails here
        self.calls.append(list(argv))
        assert argv[:2] == ["podman", "inspect"] and argv[-1] == "openbao-in-8200"
        networks = {"a": {"IPAddress": "10.89.1.2"}, "b": {"IPAddress": FORWARDER}}
        return Result(argv, 0 if self.answers else 125, json.dumps(networks), "")


def behind_forwarder(rt, runtime="podman") -> ForwarderHost:
    """The application that runs OpenBao, with its forwarder on a host."""
    rt.store.put("workload", "openbao", {
        "id": "openbao", "name": "OpenBao", "adapter": "openbao", "host_id": "h1",
        "runtime": runtime, "state": "running",
        "services": [{"name": "server", "ports": [{"container": 8200, "exposure": "lan"}]}],
    })  # fmt: skip
    host = ForwarderHost()
    rt.host_runner = lambda host_id: host if host_id == "h1" else None
    return host


def install(monkeypatch) -> AppBao:
    fake = AppBao()
    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(fake))
    secretstore._clients.clear()
    secretstore._synced.clear()
    return fake


async def in_use(rt, bao, **kw):
    """OpenBao run by OpsTend, set up and holding the secrets."""
    settings = await managed(rt, **kw)
    await secretstore.move(rt, "openbao")
    return settings


def as_app(role_id: str, secret_id: str) -> openbao.Client:
    return openbao.Client("https://10.0.0.5:8200", "", role_id=role_id, secret_id=secret_id)


SOCKET_CONFIG = f'listener "unix" {{ address = "/openbao/data/{openbao_rights.SOCKET}" }}'


class HostAgent:
    """The host agent of OpenBao's host: runs `opstend openbao-rights` in-process, with
    the fake's socket in place of the real one."""

    def __init__(self, bao: AppBao):
        self.bao = bao
        self.calls: list[tuple[list[str], bytes]] = []

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        self.calls.append((argv, input_data))
        assert argv[1:] == ["openbao-rights"]

        @contextlib.contextmanager
        def connect(workload):
            assert workload == "openbao"
            yield self.bao.socket()

        code, answer = openbao_rights.handle(input_data, connect)
        return Result(argv, code, json.dumps(answer) + "\n", "")


def on_host(rt, bao, socket=True) -> HostAgent:
    """The application that runs OpenBao, on a host whose agent answers. `socket`: its
    adapter has the local socket (1.1.0 and newer)."""
    files = [{"service": "server", "path": "/openbao/config/opstend.hcl",
              "content": SOCKET_CONFIG if socket else 'listener "tcp" {}'}]  # fmt: skip
    rt.store.put("workload", "openbao", {
        "id": "openbao", "name": "OpenBao", "adapter": "openbao", "host_id": "h1",
        "adapter_version": "1.1.0" if socket else "1.0.1", "state": "running", "files": files,
    })  # fmt: skip
    agent = HostAgent(bao)
    rt.host_runner = lambda host_id: agent if host_id == "h1" else None
    return agent
