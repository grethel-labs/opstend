"""Access to OpenBao for applications outside OpsTend (opstend.appaccess).

Paths and policies are checked in code: an access reads only below `apps/<name>/` and
never writes. See docs/design-app-access.md.
"""

import pytest

from opstend import appaccess

# -- names, prefixes and the policy ----------------------------------------------------


@pytest.mark.parametrize("name", ["workstation", "ws-1", "a", "x" * 40])
def test_names_that_are_allowed(name):
    assert appaccess.valid_name(name) == name


@pytest.mark.parametrize("name", ["", "-ws", "Work", "ws_1", "ws/1", "x" * 41, "ws.1", "a b"])
def test_names_that_are_refused(name):
    with pytest.raises(ValueError):
        appaccess.valid_name(name)


def test_the_role_and_policy_are_named_after_the_access():
    assert appaccess.role_name("workstation") == "opstend-app-workstation"


@pytest.mark.parametrize(
    ("raw", "wanted"),
    [
        ("apps/workstation/", "apps/workstation/"),
        ("apps/workstation", "apps/workstation/"),
        ("apps/workstation/ws-main", "apps/workstation/ws-main/"),
        ("apps/workstation/ws-main/", "apps/workstation/ws-main/"),
        ("/apps/workstation/ws.tv_1/", "apps/workstation/ws.tv_1/"),
    ],
)
def test_prefixes_below_the_access_are_taken(raw, wanted):
    assert appaccess.prefix("workstation", raw) == wanted


@pytest.mark.parametrize(
    "raw",
    [
        "apps/other/",
        "apps/workstationx/",
        "apps/workstation-2/",
        "apps/",
        "apps",
        "",
        "../",
        "apps/workstation/../other/",
        "apps/workstation/./",
        "apps/workstation//x/",
        "*",
        "apps/*",
        "apps/workstation/*",
        "apps/workstation/+/",
        "apps/workstation/a*/",
        "services/workstation/",
        "opstend/apps/workstation/",
        "apps/workstation/ws\n/",
        'apps/workstation/ws"/',
        "apps/workstation/WS/",
        "apps/workstation/" + "a/" * 9,
    ],
)
def test_prefixes_outside_the_access_are_refused(raw):
    with pytest.raises(ValueError):
        appaccess.prefix("workstation", raw)


def test_the_policy_reads_and_lists_below_each_prefix_and_nothing_else():
    rules = appaccess.rules("workstation", ["apps/workstation/"])
    assert 'path "opstend/data/apps/workstation/*" { capabilities = ["read"] }' in rules
    assert 'path "opstend/metadata/apps/workstation/*" { capabilities = ["read", "list"] }' in rules
    assert [line for line in rules.splitlines() if line.startswith("path")] == [
        'path "opstend/data/apps/workstation/*" { capabilities = ["read"] }',
        'path "opstend/metadata/apps/workstation/*" { capabilities = ["read", "list"] }',
    ]
    appaccess.check_rules("workstation", rules)


def test_the_policy_is_checked_again_before_it_is_written():
    good = appaccess.rules("workstation", ["apps/workstation/"])
    for bad in (
        good + '\npath "opstend/data/apps/other/*" { capabilities = ["read"] }',
        good + '\npath "sys/*" { capabilities = ["read"] }',
        good.replace('["read"]', '["read", "update"]'),
        good.replace('["read", "list"]', '["read", "list", "delete"]'),
        good + '\npath "opstend/data/apps/workstation/*" { capabilities = ["create"] }',
        good + "\nsomething else",
    ):
        with pytest.raises(ValueError):
            appaccess.check_rules("workstation", bad)


def test_rules_refuse_a_prefix_that_did_not_pass_the_check():
    with pytest.raises(ValueError):
        appaccess.rules("workstation", ["apps/other/"])


@pytest.mark.parametrize(
    ("rel", "wanted"),
    [("ws-tv/tv", "apps/workstation/ws-tv/tv"), ("ws-main/anna", "apps/workstation/ws-main/anna")],
)
def test_a_value_path_lies_below_the_access(rel, wanted):
    assert appaccess.value_path("workstation", rel) == wanted


@pytest.mark.parametrize("rel", ["", "/", "a/", "../x", "a//b", "*", "a/*", "/x", "A"])
def test_value_paths_outside_or_odd_are_refused(rel):
    with pytest.raises(ValueError):
        appaccess.value_path("workstation", rel)


@pytest.mark.parametrize("field", ["password", "api_key", "a.b-c", "P1"])
def test_fields_that_are_allowed(field):
    assert appaccess.valid_field(field) == field


@pytest.mark.parametrize("field", ["", "a b", "a/b", "x" * 65, 'a"'])
def test_fields_that_are_refused(field):
    with pytest.raises(ValueError):
        appaccess.valid_field(field)


def test_a_generated_value_is_long_and_of_letters_and_digits():
    values = {appaccess.generate() for _ in range(20)}
    assert len(values) == 20
    assert all(len(v) == 32 and v.isalnum() and v.isascii() for v in values)
    assert len(appaccess.generate(64)) == 64


# -- a fake OpenBao that knows AppRoles of applications, rights and fields --------------

import base64  # noqa: E402
import json  # noqa: E402

import httpx  # noqa: E402

from opstend import openbao, secretstore  # noqa: E402
from test_openbao import FakeBao, managed, rt  # noqa: E402, F401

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
        self.issued = 0

    def policies_of(self, token):
        held = self.tokens.get(token)
        if held == "root":
            return None  # everything
        names = [held] if isinstance(held, str) else list(held or [])
        return "\n".join(self.policies.get(n, "") for n in names)

    def may(self, token, path, cap):
        rules = self.policies_of(token)
        return rules is None or cap in allowed(rules, path)

    def __call__(self, request):
        path = request.url.path.removeprefix("/v1/")
        body = json.loads(request.content) if request.content else {}
        token = request.headers.get("x-vault-token")
        method = request.method

        def ok(data=None, status=200):
            self.requests.append((method, path))
            return httpx.Response(status, json=data if data is not None else {})

        def denied():
            return ok({"errors": ["permission denied"]}, 403)

        if path.startswith("sys/generate-root/"):
            return self.generate_root(path, method, body, ok)
        if self.sealed or path in ("sys/seal-status", "sys/health", "sys/init", "sys/unseal"):
            return super().__call__(request)
        if path == "auth/approle/login" and body.get("role_id", "").startswith("rid-"):
            name = body["role_id"].removeprefix("rid-")
            ids = self.secret_ids.get(name, {})
            if body.get("secret_id") not in ids.values():
                return ok({"errors": ["invalid role or secret ID"]}, 400)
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
                return ok({"data": self.app_roles[name]}) if name in self.app_roles else ok(status=404)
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
            return ok({"data": {"current_version": self.data[key]["version"]}}) \
                if key in self.data else ok(status=404)  # fmt: skip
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
            encoded = bytes(x ^ y for x, y in zip(root.encode(), a["otp"].encode(), strict=True))
            self.attempt = None
            return ok({"started": True, "complete": True, "progress": self.threshold,
                       "required": self.threshold,
                       "encoded_token": base64.b64encode(encoded).decode().rstrip("=")})  # fmt: skip
        return ok({"errors": [f"unknown {path}"]}, 404)


@pytest.fixture
def bao(monkeypatch):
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


# -- accesses ----------------------------------------------------------------------------


async def test_an_access_reads_below_its_prefix_and_nothing_else(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    assert made["role_id"] == "rid-workstation" and made["secret_id"].startswith("sid-")
    assert bao.policies["opstend-app-workstation"] == appaccess.rules(
        "workstation", ["apps/workstation/"]
    )
    role = bao.app_roles["workstation"]
    assert role["token_policies"] == ["opstend-app-workstation"]
    assert (role["token_ttl"], role["token_max_ttl"]) == ("15m", "1h")
    assert (role["secret_id_ttl"], role["secret_id_num_uses"]) == ("8760h", 0)
    bao.data["apps/workstation/ws-main/anna"] = {"data": {"password": "pw-a"}, "version": 1}
    bao.data["apps/other/x"] = {"data": {"password": "pw-o"}, "version": 1}
    app = as_app(made["role_id"], made["secret_id"])
    got = app.request("GET", "opstend/data/apps/workstation/ws-main/anna")
    assert got["data"]["data"] == {"password": "pw-a"}
    assert app.request("LIST", "opstend/metadata/apps/workstation/")["data"]["keys"] == ["ws-main/"]
    with pytest.raises(openbao.Unavailable, match="403"):
        app.request("GET", "opstend/data/apps/other/x")
    with pytest.raises(openbao.Unavailable, match="403"):
        app.request("POST", "opstend/data/apps/workstation/ws-main/anna", {"data": {"x": "y"}})


async def test_the_record_keeps_neither_role_id_nor_secret_id(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(
        rt,
        appaccess.Request(name="workstation", secret_id_days=30, secret_id_uses=5,
                          cidrs=["10.20.10.0/24"]),
        "ada",
    )  # fmt: skip
    doc = rt.store.get(appaccess.KIND, "workstation")
    assert doc["prefixes"] == ["apps/workstation/"] and doc["by"] == "ada"
    assert doc["secret_id_days"] == 30 and doc["expires_at"]
    dumped = json.dumps(rt.store.dump())
    assert made["role_id"] not in dumped and made["secret_id"] not in dumped
    role = bao.app_roles["workstation"]
    assert (role["secret_id_ttl"], role["secret_id_num_uses"]) == ("720h", 5)
    assert role["secret_id_bound_cidrs"] == ["10.20.10.0/24"]
    assert role["token_bound_cidrs"] == ["10.20.10.0/24"]


async def test_an_access_is_refused_where_an_application_of_opstend_lives(rt, bao):
    await in_use(rt, bao)
    rt.store.put("workload", "wiki", {"id": "wiki", "name": "Wiki", "host_id": "linux:a"})
    with pytest.raises(appaccess.Conflict):
        await appaccess.create(rt, appaccess.Request(name="wiki"), "ada")
    assert "opstend-app-wiki" not in bao.policies


async def test_a_second_access_of_the_same_name_is_refused(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    with pytest.raises(appaccess.Conflict):
        await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")


async def test_a_failed_create_leaves_nothing_behind(rt, bao, monkeypatch):
    await in_use(rt, bao)

    def broken(self, role):
        raise openbao.Unavailable("OpenBao refused it")

    monkeypatch.setattr(openbao.Client, "new_secret_id", broken)
    with pytest.raises(openbao.Unavailable):
        await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    assert "workstation" not in bao.app_roles
    assert "opstend-app-workstation" not in bao.policies
    assert rt.store.get(appaccess.KIND, "workstation") is None


async def test_renewing_gives_a_new_secret_id_and_ends_the_old_ones(rt, bao):
    await in_use(rt, bao)
    first = await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    second = await appaccess.renew(rt, "workstation", keep_old=False, user="ada")
    assert second["secret_id"] != first["secret_id"]
    assert list(bao.secret_ids["workstation"].values()) == [second["secret_id"]]
    third = await appaccess.renew(rt, "workstation", keep_old=True, user="ada")
    assert set(bao.secret_ids["workstation"].values()) == {second["secret_id"], third["secret_id"]}
    assert rt.store.get(appaccess.KIND, "workstation")["renewed_by"] == "ada"


async def test_removing_an_access_ends_its_role_and_policy(rt, bao):
    await in_use(rt, bao)
    made = await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.remove(rt, "workstation", "ada")
    assert "workstation" not in bao.app_roles and "opstend-app-workstation" not in bao.policies
    assert rt.store.get(appaccess.KIND, "workstation") is None
    with pytest.raises(openbao.Unavailable):
        as_app(made["role_id"], made["secret_id"]).request("GET", "opstend/data/apps/x")


async def test_the_overview_says_whether_openbao_still_knows_each_access(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.create(rt, appaccess.Request(name="printer"), "ada")
    bao.app_roles.pop("printer")
    seen = await appaccess.overview(rt)
    assert seen["rights"]["state"] == "ok"
    present = {a["name"]: a["present"] for a in seen["accesses"]}
    assert present == {"printer": False, "workstation": True}
    assert "role_id" not in json.dumps(seen)


# -- values ----------------------------------------------------------------------------


async def test_a_generated_value_is_stored_and_shown_once(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    made = await appaccess.put_value(rt, "workstation", "ws-tv/tv", "password", None, 32, "ada")
    assert len(made["value"]) == 32
    assert bao.data["apps/workstation/ws-tv/tv"]["data"] == {"password": made["value"]}
    record = rt.store.get(appaccess.VALUE, "workstation:ws-tv/tv")
    assert record["fields"] == ["password"] and record["by"] == "ada"
    assert made["value"] not in json.dumps(rt.store.dump())


async def test_a_typed_value_is_not_given_back(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    made = await appaccess.put_value(
        rt, "workstation", "ws-main/anna", "password", "typed-pw", 32, "ada"
    )
    assert made.get("value") is None
    assert bao.data["apps/workstation/ws-main/anna"]["data"] == {"password": "typed-pw"}


async def test_a_second_field_keeps_the_first(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/ben", "password", "a", 32, "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/ben", "pin", "1234", 32, "ada")
    assert bao.data["apps/workstation/ws-main/ben"]["data"] == {"password": "a", "pin": "1234"}
    assert rt.store.get(appaccess.VALUE, "workstation:ws-main/ben")["fields"] == ["password", "pin"]


async def test_values_are_listed_by_path_and_field_never_by_value(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    # One made in OpenBao by hand: its path shows, its fields are not known here.
    bao.data["apps/workstation/ws-tv/tv"] = {"data": {"password": "pw-2"}, "version": 1}
    found = await appaccess.values(rt, "workstation")
    assert [(v["path"], v["fields"]) for v in found] == [
        ("ws-main/anna", ["password"]),
        ("ws-tv/tv", []),
    ]
    assert "pw-1" not in json.dumps(found) and "pw-2" not in json.dumps(found)


async def test_a_value_is_revealed_and_that_is_recorded_without_it(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    assert await appaccess.reveal(rt, "workstation", "ws-main/anna", "password", "ada") == "pw-1"
    rows = [r for r in rt.audit.entries(limit=50) if r["action"] == "secrets.app_value.reveal"]
    assert rows and rows[0]["detail"] == {"path": "ws-main/anna", "field": "password"}
    with pytest.raises(LookupError):
        await appaccess.reveal(rt, "workstation", "ws-main/anna", "pin", "ada")


async def test_values_need_their_access_and_stay_below_it(rt, bao):
    await in_use(rt, bao)
    with pytest.raises(LookupError):
        await appaccess.put_value(rt, "workstation", "a/b", "password", "x", 32, "ada")
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    with pytest.raises(ValueError):
        await appaccess.put_value(rt, "workstation", "../other/x", "password", "x", 32, "ada")
    with pytest.raises(ValueError):
        await appaccess.put_value(rt, "workstation", "a/b", "pass word", "x", 32, "ada")


async def test_removing_a_value_deletes_it_everywhere(rt, bao):
    await in_use(rt, bao)
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    await appaccess.put_value(rt, "workstation", "ws-main/anna", "password", "pw-1", 32, "ada")
    await appaccess.remove_value(rt, "workstation", "ws-main/anna", "ada")
    assert "apps/workstation/ws-main/anna" not in bao.data
    assert rt.store.get(appaccess.VALUE, "workstation:ws-main/anna") is None


# -- OpsTend's own rights, once ----------------------------------------------------------

from opstend.onboarding.tasks import Progress, Task  # noqa: E402


def progress() -> Progress:
    return Progress(Task(id="t", kind="secrets-rights", title="x"), lambda task: None)


async def made_before(rt, bao, **kw):
    """An installation made before this feature: OpsTend's policy without the rights."""
    settings = await in_use(rt, bao, **kw)
    bao.policies["opstend"] = OLD_RULES
    return settings


async def test_a_new_installation_has_the_rights(rt, bao):
    await in_use(rt, bao)
    assert appaccess.rights(rt)["state"] == "ok"


async def test_an_installation_made_before_gets_the_rights_once_with_kept_shares(rt, bao):
    await made_before(rt, bao)
    assert appaccess.rights(rt)["state"] == "missing"
    with pytest.raises(appaccess.Conflict, match="more rights"):
        await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")
    step = progress()
    await appaccess.upgrade(rt, [], restart=False, progress=step)
    assert [s.state for s in step.task.steps] == ["done"] * 5
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES
    assert not bao.root_tokens and bao.attempt is None  # the root token is gone at once
    assert appaccess.rights(rt)["state"] == "ok"
    await appaccess.create(rt, appaccess.Request(name="workstation"), "ada")


async def test_in_manual_mode_the_person_gives_the_shares(rt, bao):
    await made_before(rt, bao, unseal="manual", shares=3, threshold=2)
    with pytest.raises(ValueError):
        await appaccess.upgrade(rt, ["share-0"], restart=False, progress=progress())
    assert bao.attempt is None  # nothing started with too few shares
    await appaccess.upgrade(rt, ["share-0", "share-2"], restart=False, progress=progress())
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES and not bao.root_tokens


async def test_the_root_token_is_revoked_even_when_the_policy_write_fails(rt, bao):
    await made_before(rt, bao)
    bao.fail_policy_write = True
    step = progress()
    with pytest.raises(openbao.Unavailable, match="storage is full"):
        await appaccess.upgrade(rt, [], restart=False, progress=step)
    assert not bao.root_tokens  # generated, then revoked
    assert bao.policies["opstend"] == OLD_RULES
    assert "failed" in [s.state for s in step.task.steps]
    assert ("POST", "auth/token/revoke-self") in bao.requests


async def test_a_wrong_share_cancels_the_attempt(rt, bao):
    await made_before(rt, bao, unseal="manual", shares=3, threshold=2)
    with pytest.raises(openbao.Unavailable):
        await appaccess.upgrade(rt, ["share-0", "wrong"], restart=False, progress=progress())
    assert bao.attempt is None and not bao.root_tokens


async def test_an_attempt_under_way_is_left_alone_unless_the_person_says_so(rt, bao):
    await made_before(rt, bao)
    bao.attempt = {"nonce": "someone-else", "otp": "x" * 28, "given": []}
    with pytest.raises(appaccess.Conflict, match="under way"):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())
    assert bao.attempt["nonce"] == "someone-else"
    await appaccess.upgrade(rt, [], restart=True, progress=progress())
    assert bao.policies["opstend"] == openbao.OPSTEND_RULES


async def test_with_your_own_openbao_opstend_names_the_lines_and_tries_nothing(rt, bao):
    await made_before(rt, bao)
    settings = secretstore.load(rt)
    await secretstore.save(rt, settings.model_copy(update={"provider": "external"}))
    seen = appaccess.rights(rt)
    assert seen["state"] == "missing" and 'path "auth/approle/role"' in seen["lines"]
    assert 'path "sys/policies/acl/opstend-app-*"' in seen["lines"]
    with pytest.raises(appaccess.Conflict):
        await appaccess.upgrade(rt, [], restart=False, progress=progress())
    assert not any(p.startswith("sys/generate-root") for _, p in bao.requests)


def test_a_root_token_is_decoded_from_its_one_time_password():
    otp = "abcdefghijklmnopqrstuvwxyz12"
    token = "s.0123456789abcdefghijklmno"[:28].ljust(28, "x")
    encoded = base64.b64encode(bytes(a ^ b for a, b in zip(token.encode(), otp.encode()))).decode()
    assert openbao.decode_root(encoded.rstrip("="), otp) == token
