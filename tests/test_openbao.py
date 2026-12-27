"""The secrets slot with OpenBao: setting it up, where secrets go, unsealing, moving."""

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import openbao, secretstore
from opstend.api.app import build_app
from opstend.cluster import datakey
from opstend.config import Config
from opstend.core.jobs import FunctionAction
from opstend.runtime import FEATURES, Runtime
from opstend.secrets import HELD_OUTSIDE
from opstend.workloads import relocate, relocate_job
from wired import followed


class FakeBao:
    """The parts of the OpenBao HTTP API OpsTend uses, with sealing and tokens."""

    def __init__(self):
        self.initialized = False
        self.sealed = True
        self.shares: list[str] = []
        self.threshold = 1
        self.given: list[str] = []
        self.tokens = {}
        self.kv = {}
        self.mounts = {"sys/": {}}
        self.auths = {"token/": {}}
        self.role = ("role-1234567", "secret-1234567")
        self.requests = []
        self.audits = {}
        self.policies = {}
        self.cert_roles = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1/")
        self.requests.append((request.method, path))
        body = json.loads(request.content) if request.content else {}
        token = request.headers.get("x-vault-token")

        def ok(data=None, status=200):
            return httpx.Response(status, json=data if data is not None else {})

        if path == "sys/health":
            return ok(status=200 if self.initialized and not self.sealed else 503)
        if path == "sys/seal-status":
            return ok({"initialized": self.initialized, "sealed": self.sealed,
                       "progress": len(self.given), "t": self.threshold, "n": len(self.shares)})  # fmt: skip
        if path == "sys/init":
            self.initialized = True
            self.shares = [f"share-{i}" for i in range(body["secret_shares"])]
            self.threshold = body["secret_threshold"]
            self.tokens["root"] = "root"
            return ok({"keys_base64": self.shares, "root_token": "root"})
        if path == "sys/unseal":
            if body.get("reset"):
                self.given = []
            elif body["key"] not in self.shares:
                return ok({"errors": ["invalid key"]}, 400)
            elif body["key"] not in self.given:
                self.given.append(body["key"])
            if len(self.given) >= self.threshold:
                self.sealed, self.given = False, []
            return ok({"sealed": self.sealed, "progress": len(self.given), "t": self.threshold,
                       "n": len(self.shares)})  # fmt: skip
        if self.sealed:
            return ok({"errors": ["Vault is sealed"]}, 503)
        if path == "auth/cert/login":
            role = self.cert_roles.get(body["name"])
            if role is None:
                return ok(
                    {"errors": ["invalid certificate or no client certificate supplied"]}, 400
                )
            token = f"node:{body['name']}"
            self.tokens[token] = role["token_policies"]
            return ok({"auth": {"client_token": token, "lease_duration": 900}})
        if path == "auth/approle/login":
            if (body["role_id"], body["secret_id"]) != self.role:
                return ok({"errors": ["invalid role"]}, 400)
            self.tokens["app"] = "opstend"
            return ok({"auth": {"client_token": "app", "lease_duration": 3600}})
        if token not in self.tokens:
            return ok({"errors": ["permission denied"]}, 403)
        if path == "auth/token/revoke-self":
            self.tokens.pop(token)
            return ok(status=204)
        if path == "sys/mounts":
            return ok({"data": self.mounts})
        if path.startswith("sys/mounts/"):
            self.mounts[path.removeprefix("sys/mounts/") + "/"] = body
            return ok(status=204)
        if path == "sys/auth":
            return ok({"data": self.auths})
        if path.startswith("sys/auth/"):
            self.auths[path.removeprefix("sys/auth/") + "/"] = body
            return ok(status=204)
        if path == "sys/audit":
            return ok({"data": self.audits})
        if path.startswith("sys/audit/"):
            self.audits[path.removeprefix("sys/audit/") + "/"] = body
            return ok(status=204)
        if path.startswith("auth/cert/certs"):
            name = path.removeprefix("auth/cert/certs").strip("/")
            if request.method == "LIST":
                return ok({"data": {"keys": sorted(self.cert_roles)}})
            if request.method == "DELETE":
                self.cert_roles.pop(name, None)
                return ok(status=204)
            self.cert_roles[name] = body
            return ok(status=204)
        if path.startswith("sys/policies/acl/") and request.method in ("PUT", "DELETE"):
            name = path.removeprefix("sys/policies/acl/")
            if request.method == "DELETE":
                self.policies.pop(name, None)
            else:
                self.policies[name] = body["policy"]
            return ok(status=204)
        if str(token).startswith("node:") and path.startswith("opstend/data/"):
            # A node may only do what its policy says.
            key = path.removeprefix("opstend/data/")
            rules = "".join(self.policies.get(p, "") for p in self.tokens[token])
            need = "read" if request.method == "GET" else "create"

            def matches(line):
                pattern = line.split('"')[1].removeprefix("opstend/data/")
                if pattern.endswith("*"):
                    return key.startswith(pattern[:-1])
                return key == pattern

            lines = [line for line in rules.splitlines() if line.startswith("path")]
            # As OpenBao: a deny wins over every other rule.
            allowed = any(matches(line) and need in line for line in lines) and not any(
                matches(line) and '"deny"' in line for line in lines
            )
            if not allowed:
                return ok({"errors": ["permission denied"]}, 403)
        if path.startswith(("sys/policies/acl/", "auth/approle/role/opstend")):
            if path.endswith("role-id"):
                return ok({"data": {"role_id": self.role[0]}})
            if path.endswith("secret-id"):
                return ok({"data": {"secret_id": self.role[1]}})
            return ok(status=204)
        if path.startswith("opstend/data/"):
            key = path.removeprefix("opstend/data/")
            if request.method == "POST":
                self.kv[key] = body["data"]["value"]
                return ok({"data": {"version": 1}})
            if key not in self.kv:
                return ok(status=404)
            return ok({"data": {"data": {"value": self.kv[key]}}})
        if path.startswith("opstend/metadata/"):
            key = path.removeprefix("opstend/metadata/")
            if request.method == "DELETE":
                self.kv.pop(key, None)
                return ok(status=204)
            if request.method == "GET" and key not in self.kv:
                return ok(status=404)  # as OpenBao: no such entry
            return ok({"data": {"keys": [k for k in self.kv if k.startswith(key)]}})
        return ok({"errors": [f"unknown {path}"]}, 404)


@pytest.fixture
def bao(monkeypatch):
    fake = FakeBao()
    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(fake))
    secretstore._clients.clear()
    secretstore._synced.clear()
    return fake


@pytest.fixture
def rt():
    runtime = Runtime(Config(), demo=True, demo_delay=0.0)
    # With the demo's data, but as a real system with no OpenBao yet (the demo shows one).
    runtime.store.delete("workload", "openbao")
    # Nor any secret yet (the demo keeps those of its application Media library).
    for doc in runtime.store.list("secret"):
        runtime.store.delete("secret", doc["id"])
    runtime.demo = False
    # Every node runs this release (the demo's nodes do not say so themselves).
    for node in runtime.store.list("node"):
        runtime.store.put("node", node["id"], {**node, "features": [*FEATURES]})
    # Set up: someone has an account (a fresh node leaves the slot alone).
    runtime.store.apply({"op": "put", "kind": "user", "id": "ada",
                         "data": {"id": "ada", "username": "ada", "role": "admin"}})  # fmt: skip

    async def write(command):
        runtime.store.apply(followed(command))  # as the other nodes receive it

    runtime.write = write
    return runtime


async def managed(rt, unseal="auto", shares=1, threshold=1):
    settings = secretstore.Settings(provider="managed", address="https://10.0.0.5:8200",
                                    ca_pem="", workload="openbao", unseal=unseal,
                                    shares=shares, threshold=threshold)  # fmt: skip
    await secretstore.initialize(rt, settings)
    assert secretstore.load(rt).provider == "managed"
    return settings


async def test_setting_up_gives_opstend_an_approle_of_its_own_and_gives_up_root(rt, bao):
    await managed(rt)
    assert bao.initialized and not bao.sealed
    assert "root" not in bao.tokens  # the root token was given up
    assert "opstend/" in bao.mounts and "approle/" in bao.auths
    creds = json.loads(rt.vault.reveal(secretstore.CREDENTIALS))
    assert (creds["role_id"], creds["secret_id"]) == bao.role
    # Kept inside OpsTend: what is needed to reach OpenBao.
    for kept in (secretstore.CREDENTIALS, secretstore.SHARES):
        assert "sealed" in rt.store.get("secret", kept)
    assert rt.store.get("secret", secretstore.SHOW_ONCE) is None


async def test_secrets_of_applications_live_in_openbao_and_only_there(rt, bao):
    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-db-ab12", "hunter2-long", label="Wiki: db", owner="workload/wiki")
    assert "sealed" not in doc and doc["held"] == HELD_OUTSIDE
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    assert bao.kv["apps/wiki/wiki-db-ab12"] == "hunter2-long"
    assert "hunter2" not in json.dumps(rt.store.dump())
    assert rt.vault.reveal("wiki-db-ab12") == "hunter2-long"
    # OpsTend's own secrets never go there.
    own = rt.vault.seal("notifications-token", "tk-123456", label="t", owner="notifications")
    assert "sealed" in own
    # Nor those of OpenBao itself.
    rt.store.put("workload", "openbao", {"id": "openbao", "adapter": "openbao", "name": "OpenBao"})
    key = rt.vault.seal("openbao-tls_key-1", "-----KEY-----", label="k", owner="workload/openbao")
    assert "sealed" in key


async def test_moving_there_and_back_keeps_every_value(rt, bao):
    values = {}
    for n in range(3):
        doc = rt.vault.seal(f"app{n}-pw", f"value-{n}-long", label="x", owner=f"workload/app{n}")
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
        values[doc["id"]] = f"value-{n}-long"
    await managed(rt)
    moved = await secretstore.move(rt, "openbao")
    assert len(moved["moved"]) >= 3 and secretstore.where(rt) == "openbao"
    assert {f"apps/app{n}/app{n}-pw" for n in range(3)} <= set(bao.kv)
    assert all(rt.vault.reveal(k) == v for k, v in values.items())
    # The data key's replacement only concerns what is sealed with it.
    assert not any(d["id"] in values for d in datakey.left_over(rt, "other-key"))
    await secretstore.move(rt, "builtin")
    assert secretstore.where(rt) == "builtin"
    assert not [k for k in bao.kv if k.startswith("apps/app")]
    assert all(rt.vault.reveal(k) == v for k, v in values.items())


async def test_automatic_mode_unseals_after_a_restart(rt, bao):
    await managed(rt)
    bao.sealed = True  # OpenBao restarted
    secretstore.watch_sync(rt)
    assert not bao.sealed


async def test_manual_mode_shows_the_shares_once_and_a_person_unseals(rt, bao):
    await managed(rt, unseal="manual", shares=3, threshold=2)
    await secretstore.move(rt, "openbao")
    assert rt.store.get("secret", secretstore.SHARES) is None
    shares = await secretstore.show_once(rt)
    assert shares == ["share-0", "share-1", "share-2"]
    with pytest.raises(LookupError):
        await secretstore.show_once(rt)
    doc = rt.vault.seal("wiki-pw", "pw-long-enough", label="x", owner="workload/wiki")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    rt.store.put("workload", "wiki", {"id": "wiki", "name": "Wiki"})
    bao.sealed = True
    secretstore.watch_sync(rt)
    assert bao.sealed  # OpsTend cannot: it has nothing
    assert secretstore.waits_for_a_person(rt) == ["Wiki"]
    bao_client = secretstore.client(rt)
    assert bao_client.unseal("share-2").sealed
    assert not bao_client.unseal("share-0").sealed
    assert secretstore.waits_for_a_person(rt) is None


async def test_a_sealed_openbao_says_so_instead_of_breaking(rt, bao):
    await managed(rt, unseal="manual")
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-pw", "pw-long-enough", label="x", owner="workload/wiki")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    bao.sealed = True
    from opstend.secrets import MissingKey

    with pytest.raises(MissingKey, match="sealed"):
        rt.vault.reveal("wiki-pw")


def test_the_api_takes_an_external_openbao_after_trying_it(monkeypatch, bao):
    bao.initialized, bao.sealed = True, False
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    rt.store.set_meta(secretstore.CONFIG, secretstore.Settings().model_dump_json())  # updated
    for doc in rt.store.list("secret"):  # with nothing to move (the demo would refuse)
        rt.store.delete("secret", doc["id"])
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        body = {"address": "https://bao.example:8200", "ca_pem": "", "role_id": "role-1234567",
                "secret_id": "wrong-secret"}  # fmt: skip
        assert client.put("/api/secrets/external", json=body).status_code == 422
        body["secret_id"] = "secret-1234567"
        answer = client.put("/api/secrets/external", json=body)
        assert answer.status_code == 200, answer.text
        assert (
            answer.json()["provider"] == "external" and answer.json()["status"]["sealed"] is False
        )
        assert "secret-1234567" not in json.dumps(rt.store.dump())
        assert client.get("/api/secrets").json()["has_credentials"]
        # In the demo, the job says it needs a real system.
        assert client.post("/api/secrets/move", json={"to": "openbao"}).status_code in (
            200,
            409,
            422,
        )


async def test_setting_up_waits_until_openbao_answers(rt, bao, monkeypatch):
    calls = []
    real = bao.__call__

    def slow(request):
        calls.append(request.url.path)
        if len(calls) <= 2:
            raise httpx.ConnectError("not yet")
        return real(request)

    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(slow))
    monkeypatch.setattr("asyncio.sleep", _instant)
    await managed(rt)
    assert bao.initialized and len(calls) > 2


async def _instant(_seconds):
    return None


async def test_moving_works_after_the_data_key_was_replaced(rt, bao):
    """Seen live: the store refused documents without ciphertext once the data key had
    been replaced, so no secret could be moved into OpenBao.
    """
    from opstend.core.store import DATA_KEY_META

    rt.store.set_meta(DATA_KEY_META, json.dumps({"current": rt.vault.key.id}))
    doc = rt.vault.seal("app-pw", "value-long-enough", label="x", owner="workload/app")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    await managed(rt)
    await secretstore.move(rt, "openbao")
    assert rt.store.get("secret", "app-pw")["held"] == HELD_OUTSIDE
    assert rt.vault.reveal("app-pw") == "value-long-enough"
    # Still refused: something sealed with another key.
    from opstend.core.store import StaleKey

    with pytest.raises(StaleKey):
        rt.store.apply({"op": "put", "kind": "secret", "id": "x",
                        "data": {"id": "x", "sealed": {"kid": "other"}}})  # fmt: skip


async def test_an_application_is_not_taken_down_when_its_secrets_cannot_be_read(rt, bao):
    """Seen live: with OpenBao stopped, closing an application off removed its containers
    and could not build them again - the application was gone until OpenBao was back.
    """
    from opstend.actions import LiveBackend

    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("broker-pw", "pw-long-enough", label="x", owner="workload/broker")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    rt.store.put("workload", "broker", {"id": "broker", "name": "Broker", "host_id": "linux:a",
                                         "secrets": {"MQTT_PASSWORD": "broker-pw"}})  # fmt: skip
    backend = LiveBackend(rt.store, {}, {}, {})
    backend.vault = rt.vault
    backend.secrets_patience = 0  # it does not wait for OpenBao to come back
    bao.sealed = True
    for action in ("workload.close", "workload.deploy", "workload.update"):
        with pytest.raises(RuntimeError, match="nothing was changed"):
            await backend.call(action, {"workload": "broker"})


async def test_each_node_reads_only_the_secrets_of_its_applications_and_what_was_granted(
    rt, bao, monkeypatch
):
    await managed(rt)
    await secretstore.move(rt, "openbao")
    monkeypatch.setattr(secretstore, "cluster_ca", lambda rt: "-----CA-----")
    for node, host in (("node-a", "linux:a"), ("node-b", "linux:b")):
        rt.store.put("node", node, {"id": node, "name": node, "host_id": host})
    for app, host in (("wiki", "linux:a"), ("chat", "linux:b")):
        rt.store.put("workload", app, {"id": app, "name": app, "host_id": host})
        doc = rt.vault.seal(f"{app}-pw", f"{app}-secret-value", label="x", owner=f"workload/{app}")
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    await secretstore.keep_nodes(rt)
    assert secretstore.nodes_ready(rt)
    assert {"opstend-node-node-a", "opstend-node-node-b"} <= set(bao.cert_roles)
    assert bao.cert_roles["opstend-node-node-a"]["allowed_common_names"] == ["node-a"]
    a = openbao.as_node("https://10.0.0.5:8200", "", "node-a", "c", "k")
    assert a.read("apps/wiki/wiki-pw") == "wiki-secret-value"
    with pytest.raises(openbao.Unavailable, match="403"):
        a.read("apps/chat/chat-pw")
    # A person grants more; it counts at once, and can be taken away.
    rt.store.put(secretstore.GRANT, "node-a:apps/chat/",
                 {"id": "node-a:apps/chat/", "node": "node-a", "area": "apps/chat/",
                  "access": "read", "by": "ada"})  # fmt: skip
    await secretstore.keep_nodes(rt)
    a.token = ""
    assert a.read("apps/chat/chat-pw") == "chat-secret-value"
    rt.store.delete(secretstore.GRANT, "node-a:apps/chat/")
    await secretstore.keep_nodes(rt)
    a.token = ""
    with pytest.raises(openbao.Unavailable, match="403"):
        a.read("apps/chat/chat-pw")
    # The access moves with an application.
    rt.store.put("workload", "chat", {"id": "chat", "name": "chat", "host_id": "linux:a"})
    await secretstore.keep_nodes(rt)
    a.token = ""
    assert a.read("apps/chat/chat-pw") == "chat-secret-value"
    # A node that left is forgotten.
    rt.store.delete("node", "node-b")
    await secretstore.keep_nodes(rt)
    assert "opstend-node-node-b" not in bao.cert_roles and "opstend-node-node-a" in bao.cert_roles


async def test_a_deployment_lets_the_node_read_its_secrets_itself(rt, bao, monkeypatch):
    from opstend.adapters.runner import Result
    from opstend.workloads import manager
    from opstend.workloads.plan import Command

    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-pw", "wiki-secret-value", label="x", owner="workload/wiki")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    rt.store.set_meta(secretstore.NODES, json.dumps({"ready": True}))
    sent = []

    class Remote:
        reads_secrets = True

        async def run(self, argv, **kw):
            sent.append(("run", argv, kw.get("input_data")))
            return Result(argv, 0, "", "")

        async def run_with_secret(self, argv, path, timeout=900):
            sent.append(("node reads", argv, path))
            return Result(argv, 0, "", "")

    plan = [Command(["podman", "secret", "create", "x", "-"], "store", stdin_secret="wiki-pw")]
    await manager.execute(plan, Remote(), rt.vault)
    assert sent == [("node reads", plan[0].argv, "apps/wiki/wiki-pw")]
    # Without nodes known to OpenBao, the leader passes the value on as before.
    rt.store.set_meta(secretstore.NODES, json.dumps({"ready": False}))
    sent.clear()
    await manager.execute(plan, Remote(), rt.vault)
    assert sent == [("run", plan[0].argv, b"wiki-secret-value")]


async def test_a_node_that_cannot_reach_openbao_gets_the_value_passed_on_but_never_past_a_refusal(
    rt, bao
):
    from opstend.adapters.runner import Result
    from opstend.workloads import manager
    from opstend.workloads.plan import Command

    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-pw", "wiki-secret-value", label="x", owner="workload/wiki")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    rt.store.set_meta(secretstore.NODES, json.dumps({"ready": True}))
    plan = [Command(["podman", "secret", "create", "x", "-"], "store", stdin_secret="wiki-pw")]

    class FarAway:
        reads_secrets = True
        got = None

        async def run(self, argv, **kw):
            FarAway.got = kw.get("input_data")
            return Result(argv, 0, "", "")

        async def run_with_secret(self, argv, path, timeout=900):
            raise ConnectionRefusedError("OpenBao cannot be reached")

    await manager.execute(plan, FarAway(), rt.vault)
    assert FarAway.got == b"wiki-secret-value"

    class Refused(FarAway):
        async def run_with_secret(self, argv, path, timeout=900):
            raise RuntimeError("OpenBao refused (403)")

    Refused.got = None
    with pytest.raises(RuntimeError, match="403"):
        await manager.execute(plan, Refused(), rt.vault)
    assert Refused.got is None


async def test_checking_secrets_before_a_rebuild_reads_no_value(rt, bao):
    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-pw", "wiki-secret-value", label="x", owner="workload/wiki")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    bao.requests.clear()
    rt.vault.check("wiki-pw")
    assert not [r for r in bao.requests if r[1].startswith("opstend/data/")]


async def test_node_access_is_written_to_openbao_only_when_it_changed(rt, bao, monkeypatch):
    await managed(rt)
    await secretstore.move(rt, "openbao")
    monkeypatch.setattr(secretstore, "cluster_ca", lambda rt: "-----CA-----")
    rt.store.put("node", "node-a", {"id": "node-a", "name": "node-a", "host_id": "linux:a"})

    def writes():
        return [r for r in bao.requests if r[0] in ("PUT", "POST") and "node-a" in r[1]]

    await secretstore.keep_nodes(rt)
    assert len(writes()) == 2  # the policy and the certificate role
    for _ in range(3):
        await secretstore.keep_nodes(rt)
    assert len(writes()) == 2
    # A change to what the node may read is written at once.
    rt.store.put(secretstore.GRANT, "node-a:apps/chat/",
                 {"id": "node-a:apps/chat/", "node": "node-a", "area": "apps/chat/",
                  "access": "read", "by": "ada"})  # fmt: skip
    await secretstore.keep_nodes(rt)
    assert len(writes()) == 4
    # Gone from OpenBao (restored, or removed by hand): written again.
    bao.cert_roles.pop("opstend-node-node-a")
    await secretstore.keep_nodes(rt)
    assert len(writes()) == 6 and "opstend-node-node-a" in bao.cert_roles
    # Once an hour everything, so a change made in OpenBao by hand does not stay.
    clock = secretstore.time.monotonic() + secretstore.RESYNC_S + 1
    monkeypatch.setattr(secretstore.time, "monotonic", lambda: clock)
    await secretstore.keep_nodes(rt)
    assert len(writes()) == 8


# -- a node that starts an application before it lives there ----------------------------

SECRET = "reader-admin_password-6435cbad"
AT = "apps/reader/" + SECRET


class NodeMachine:
    """A node's own machine: runs what the leader sends and reads a secret from OpenBao
    with its own certificate, as `/cluster/exec` does; a refusal stops the command.
    """

    reads_secrets = True

    def __init__(self, log, host, node, fail=""):
        self.log, self.host, self.node, self.fail = log, host, node, fail
        self.removed: set[str] = set()  # containers Podman no longer lists

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        from opstend.adapters.runner import Result

        line = " ".join(argv)
        self.log.append(f"{self.host}: {line}")
        if self.fail and self.fail in line:
            raise RuntimeError("boom")
        out = ""
        if argv[:2] == ["podman", "rm"]:
            self.removed.update(argv[2:])
        if "IDMappings" in line:
            out = json.dumps({"UidMap": ["0:100000:65536"]})
        elif "State.Running" in line:
            there = [n for n in argv[4:] if n not in self.removed]
            out = "".join(f"{n}\ttrue\trunning\t0\t{{}}\t\n" for n in there)
        elif "ExitCode" in line:
            out = "running|0|0|false"
        return Result(argv, 0, out, "")

    async def run_with_secret(self, argv, path, timeout=900):
        from opstend.adapters.runner import Result

        try:
            openbao.as_node("https://10.0.0.5:8200", "", self.node, "c", "k").read(path)
        except openbao.Unavailable as exc:
            self.log.append(f"{self.host}: refused {path}")
            raise RuntimeError(f"OpenBao: {exc}") from exc
        self.log.append(f"{self.host}: read {path}")
        return Result(argv, 0, "", "")


def reads(node):
    """Whether `node` may read the application's secret in OpenBao right now."""
    try:
        openbao.as_node("https://10.0.0.5:8200", "", node, "c", "k").read(AT)
    except openbao.Unavailable as exc:
        assert "403" in str(exc)
        return False
    return True


async def two_nodes(rt, monkeypatch, *, volumes=True, fail=""):
    """Two nodes with their machines, an application with a secret in OpenBao on the first,
    and the leader's actions that start it elsewhere carried out live.
    """
    import asyncio

    from opstend.actions import LiveBackend
    from opstend.cluster.consensus import Role
    from opstend.core.models import Host, Platform
    from opstend.workloads.models import Workload

    sleep = asyncio.sleep
    monkeypatch.setattr(asyncio, "sleep", lambda _s: sleep(0))
    monkeypatch.setattr(secretstore, "cluster_ca", lambda rt: "-----CA-----")
    monkeypatch.setattr(secretstore, "_starting_jobs", set(), raising=False)
    rt.raft.role = Role.LEADER
    rt.engine._writer = rt.write
    await managed(rt)
    await secretstore.move(rt, "openbao")
    log = []
    machines = {}
    for name, address in (("a", "10.0.0.1"), ("b", "10.0.0.2")):
        host = f"linux:{name}"
        rt.store.put("host", host, Host(id=host, name=name, platform=Platform.LINUX,
                                        address=address))  # fmt: skip
        rt.store.put("node", f"node-{name}", {"id": f"node-{name}", "name": name,
                                              "host_id": host, "state": "healthy"})  # fmt: skip
        runner = NodeMachine(log, name, f"node-{name}", fail if name == "b" else "")
        machines[host] = SimpleNamespace(runner=runner)
    doc = rt.vault.seal(SECRET, "admin-password-value", label="x", owner="workload/reader")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    web = {"name": "web", "image": "ghcr.io/miniflux/miniflux:2"}
    if volumes:
        web["volumes"] = [{"name": "data", "path": "/data"}]
    reader = Workload.model_validate({"id": "reader", "name": "Reader", "state": "running",
                                      "host_id": "linux:a", "services": [web],
                                      "secrets": {"ADMIN_PASSWORD": SECRET}})  # fmt: skip
    rt.store.put("workload", "reader", reader)
    await secretstore.keep_nodes(rt)
    assert secretstore.nodes_ready(rt) and reads("node-a") and not reads("node-b")

    async def pull(target, volume, source, out, into):
        log.append(f"copy {volume} {source}->{target}")
        return {"manifest": {"files": {}}, "bytes": 1}

    backend = LiveBackend(rt.store, {}, {}, machines)
    backend.vault, backend.write, backend.pull = rt.vault, rt.write, pull
    backend.secret_access = lambda: secretstore.keep_nodes(rt)
    for action in ("workload.move", "workload.recover"):
        rt.registry._actions[action] = FunctionAction(
            action, "x", describe=lambda p: "",
            execute=lambda p, ctx, action=action: backend.call(action, p),
        )  # fmt: skip
    return log, backend


async def run_job(rt, action, **params):
    from opstend.core.jobs import Job, Step

    job = Job(title=action, category="x", target="workload/reader",
              steps=[Step(action=action, params=params)])  # fmt: skip
    job = await rt.engine.preview(job, auto_approve=True)
    return await rt.engine.run(job.id)


async def test_a_moved_application_reads_its_secrets_on_the_new_host(rt, bao, monkeypatch):
    """Seen live: moving an application whose secret is in OpenBao failed - the node it
    went to was refused (403), because it could read only what already lived there.
    """
    log, _backend = await two_nodes(rt, monkeypatch)
    job = await run_job(rt, "workload.move", workload="reader", host="linux:b")
    assert job.state == "succeeded", job.steps[0].error
    assert f"b: read {AT}" in log
    assert rt.store.get("workload", "reader")["host_id"] == "linux:b"
    # The access went with the application, at once: no loop of the leader ran since.
    assert reads("node-b") and not reads("node-a")


async def test_with_openbao_only_a_moved_applications_secret_is_read_by_the_new_node_only(
    rt, bao, monkeypatch
):
    """OpenBao is the only place for the secret - no built-in copy - and the access goes
    with the application at once: the new node reads it, the old one no longer does."""
    log, _backend = await two_nodes(rt, monkeypatch)
    assert secretstore.load(rt).active and secretstore.where(rt) == "openbao"
    stored = rt.store.get("secret", SECRET)
    assert stored.get("held") == "openbao" and "sealed" not in stored  # nothing built in
    assert not any("sealed" in d for d in secretstore.movable(rt))
    job = await run_job(rt, "workload.move", workload="reader", host="linux:b")
    assert job.state == "succeeded", job.steps[0].error
    assert f"b: read {AT}" in log
    assert reads("node-b") and not reads("node-a")
    assert rt.vault.reveal(SECRET) == "admin-password-value"


async def test_a_failed_move_takes_the_access_of_the_target_away_again(rt, bao, monkeypatch):
    log, _backend = await two_nodes(rt, monkeypatch, fail="podman start reader-web")
    job = await run_job(rt, "workload.move", workload="reader", host="linux:b")
    assert job.state == "failed" and "runs on the old host again" in job.steps[0].error
    # Granted before the target read the secret, gone once the step was over.
    read = log.index(f"b: read {AT}")
    assert read < log.index("b: podman start reader-web")
    assert rt.store.get("workload", "reader")["host_id"] == "linux:a"
    assert not reads("node-b") and reads("node-a")
    assert "apps/reader/" not in bao.policies["opstend-node-node-b"]


async def test_an_application_recovered_on_another_host_reads_its_secrets_there(
    rt, bao, monkeypatch
):
    log, _backend = await two_nodes(rt, monkeypatch, volumes=False)
    rt.store.put("node", "node-a", rt.store.get("node", "node-a") | {"state": "down"})
    job = await run_job(rt, "workload.recover", workload="reader", backup="", host="linux:b")
    assert job.state == "succeeded", job.steps[0].error
    assert f"b: read {AT}" in log
    assert rt.store.get("workload", "reader")["host_id"] == "linux:b"
    assert reads("node-b") and not reads("node-a")


async def test_a_failed_recovery_takes_the_access_away_again(rt, bao, monkeypatch):
    log, _backend = await two_nodes(rt, monkeypatch, volumes=False, fail="podman inspect")
    rt.store.put("node", "node-a", rt.store.get("node", "node-a") | {"state": "down"})
    job = await run_job(rt, "workload.recover", workload="reader", backup="", host="linux:b")
    assert job.state == "failed"
    assert f"b: read {AT}" in log
    assert not reads("node-b")


async def test_a_sandbox_on_another_host_reads_the_secrets_of_its_application(rt, bao, monkeypatch):
    from opstend.workloads import backups

    log, backend = await two_nodes(rt, monkeypatch, volumes=False)
    ops = backend.backup_ops()
    current = ops.workload("reader")
    side, _host = backend._side("linux:b")
    outcome = await ops._try_without_data(current, current.model_copy(deep=True), side)
    assert outcome.ok, outcome.error
    assert f"b: read {AT}" in log
    # The sandbox is gone, and so is the access of its host.
    assert not rt.store.list(backups.SANDBOX)
    assert not reads("node-b") and reads("node-a")


async def test_a_new_target_is_written_to_openbao_at_once(rt, bao, monkeypatch):
    """Since policies are written only when they changed (or once an hour), a target
    must count as a change, or its node would wait up to an hour.
    """
    await two_nodes(rt, monkeypatch)

    def writes():
        return [r for r in bao.requests if r[0] in ("PUT", "POST") and "node-node-b" in r[1]]

    before = len(writes())
    job = {"id": "j1", "state": "running", "steps": [
        {"action": "workload.move", "state": "running",
         "params": {"workload": "reader", "host": "linux:b"}}]}  # fmt: skip
    rt.store.put("job", "j1", job)
    await secretstore.keep_nodes(rt)
    assert len(writes()) == before + 2 and reads("node-b")
    # Only while the step runs; an application that did not go there is not read there.
    rt.store.put("job", "j1", job | {"state": "failed", "steps": [
        {**job["steps"][0], "state": "failed"}]})  # fmt: skip
    await secretstore.keep_nodes(rt)
    assert len(writes()) == before + 4 and not reads("node-b")
    # A step that waits, or of another kind, reaches nothing.
    rt.store.put("job", "j1", job | {"steps": [{**job["steps"][0], "state": "pending"}]})
    rt.store.put("job", "j2", job | {"id": "j2", "steps": [
        {**job["steps"][0], "action": "workload.backup"}]})  # fmt: skip
    assert secretstore.automatic(rt, "node-b") == []


async def test_a_sandbox_copy_reads_the_secrets_of_the_application_it_copies(rt, bao, monkeypatch):
    await two_nodes(rt, monkeypatch)
    copy = rt.store.get("workload", "reader") | {
        "id": "reader-sbx",
        "host_id": "linux:b",
        "sandbox_of": "reader",
        "state": "running",
    }
    rt.store.put("workload", "reader-sbx", copy)
    assert secretstore.automatic(rt, "node-b") == ["apps/reader-sbx/", "apps/reader/"]
    assert secretstore.automatic(rt, "node-a") == ["apps/reader/"]


# -- OpenBao holds the secrets; OpsTend keeps only its own access data -------------------


def live(rt):
    """The runtime's jobs with the real backend (the demo's refuses OpenBao's steps)."""
    from opstend.actions import LiveBackend, register
    from opstend.core.jobs import ActionRegistry

    backend = LiveBackend(rt.store, {}, {}, {})
    backend.vault = rt.vault
    backend.write = rt.write
    backend.secrets = rt.secrets_action
    registry = ActionRegistry()
    register(registry, rt.store, backend)
    rt.engine.registry = registry
    rt.engine._writer = rt.write
    rt.demo = False
    return backend


def test_only_opstends_own_access_data_stays_built_in():
    from opstend.secrets import access_purpose, bootstrap, outside_path

    for owner in ("secrets", "offsite", "integration/pve", "vpn/site", "network_source/gw",
                  "notifications", "identity", "user/ada", "backups"):  # fmt: skip
        assert bootstrap(owner), owner
    for owner in ("workload/wiki", "zorec/cloud", "vulnerability-data"):
        assert not bootstrap(owner), owner
    assert access_purpose("offsite") == "restore OpenBao"
    assert access_purpose("user/ada") == "sign in"
    # Applications under apps/ (nodes read there), services where only OpsTend reads.
    assert outside_path("w-pw", "workload/wiki") == "apps/wiki/w-pw"
    assert outside_path("zorec-cloud", "zorec/cloud") == "services/zorec/cloud/zorec-cloud"


async def test_a_new_opstend_keeps_no_secret_of_an_application_built_in(rt, bao):
    from opstend.secrets import NotReady

    await secretstore.save(rt, secretstore.Settings(provider="managed"))
    with pytest.raises(NotReady, match="being set up"):
        rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")
    with pytest.raises(NotReady):
        rt.vault.seal("zorec-cloud", "sk-long-key", label="x", owner="zorec/cloud")
    # What OpsTend needs while OpenBao is not there keeps working.
    for owner in ("notifications", "user/ada", "offsite", "integration/pve"):
        assert "sealed" in rt.vault.seal(f"s-{owner}", "value-long", label="x", owner=owner)
    # Your own OpenBao, not entered yet: the reason says where to enter it.
    await secretstore.save(rt, secretstore.Settings(provider="external", unseal="external"))
    with pytest.raises(NotReady, match="Settings, Secrets"):
        rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")


async def test_a_new_opstend_sets_openbao_up_by_itself_as_a_system_service(rt, bao):
    from opstend.core.jobs import JobState
    from opstend.workloads.models import RecoveryPolicy

    live(rt)
    # The first account chose it on the setup screen (OpsTend runs OpenBao, the default).
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None and job.state == JobState.SCHEDULED and job.approved_by == "ada"
    assert [s.action for s in job.steps] == [
        "workload.deploy", "secrets.initialize", "secrets.move"
    ]  # fmt: skip
    w = rt.store.get("workload", job.steps[0].params["workload"])
    assert w["adapter"] == "openbao" and w["host_id"] == job.steps[0].params["host"]
    assert w["recovery"] == RecoveryPolicy.AUTOMATIC  # recovered elsewhere by itself
    # Its own key is OpsTend's access data: OpenBao starts without OpenBao.
    key = rt.store.get("secret", w["secrets"]["TLS_KEY"])
    assert "sealed" in key and key["owner"] == f"workload/{w['id']}"
    # A second look makes no second job.
    await secretstore.ensure(rt)
    assert len([j for j in rt.engine.list() if j.target == secretstore.TARGET]) == 1
    # Then the job runs: OpenBao is set up, and holds the next secret.
    await secretstore.initialize(rt, secretstore.Settings.model_validate(
        job.steps[1].params["settings"]))  # fmt: skip
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")
    assert doc["held"] == HELD_OUTSIDE and bao.kv["apps/wiki/wiki-pw"] == "hunter2-long"


def started_with(w: dict, name: str) -> str:
    """The value of an environment variable a service of this workload starts with."""
    return next(e["value"] for svc in w["services"] for e in svc["env"] if e["name"] == name)


async def test_openbao_setup_reuses_the_workload_after_leader_loss(rt, bao, monkeypatch):
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    write = rt.write

    async def lose_lead(command):
        await write(command)
        if command.get("kind") == "workload":
            raise ConnectionError("leadership changed after committing the workload")

    with monkeypatch.context() as change:
        change.setattr(rt, "write", lose_lead)
        with pytest.raises(ConnectionError):
            await secretstore.ensure(rt)

    before = rt.store.get("workload", "openbao")
    assert before is not None
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None
    [workload] = [w for w in rt.store.list("workload") if w.get("adapter") == "openbao"]
    assert workload["id"] == job.steps[0].params["workload"] == before["id"]
    assert workload["settings"]["tls_cert"] == before["settings"]["tls_cert"]
    assert workload["secrets"] == before["secrets"]


async def test_openbao_starts_with_the_certificate_it_was_given(rt, bao):
    # Found live: the certificate is made once the host is known, after the application was
    # built, and OpenBao started with the placeholder instead and never came up.
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None
    w = rt.store.get("workload", job.steps[0].params["workload"])
    cert = job.steps[1].params["settings"]["ca_pem"]
    assert "BEGIN CERTIFICATE" in cert
    assert w["settings"]["tls_cert"] == cert
    assert started_with(w, "TLS_CERT") == cert
    # An earlier try stored with the placeholder is repaired when it is set up again.
    for svc in w["services"]:
        for e in svc["env"]:
            if e["name"] == "TLS_CERT":
                e["value"] = "pending"
    await rt.write(followed({"op": "put", "kind": "workload", "id": w["id"], "data": w}))
    await rt.engine.reject(job.id, "ada")
    again = await secretstore.setup(rt, "ada")
    w = rt.store.get("workload", again.steps[0].params["workload"])
    assert started_with(w, "TLS_CERT") == w["settings"]["tls_cert"] == cert


async def test_the_setup_and_the_offered_move_stay_until_they_ran_or_a_person_decided(rt, bao):
    # Found live: on a new OpsTend the setup job was asked again under a policy that lets a
    # person decide on deployments, then withdrawn by the reconciler as an offer of its own
    # that was no longer wanted, and made anew every few seconds; OpenBao never came.
    from opstend.core.jobs import JobState

    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None
    await rt._follow_policy()
    await rt.reconciler.act([])
    assert rt.engine.get(job.id).state == JobState.SCHEDULED
    assert rt.engine.get(job.id).approved_by == "ada"
    # Retried after a failure, it is still the person's choice that approves it.
    await rt.engine.reject(job.id, "ada")
    await secretstore.ensure(rt)
    again = secretstore.setting_up(rt)
    assert again is not None and again.approved_by == "ada"
    assert secretstore.load(rt).chosen_by == "ada"
    # What waits for a person (the move offered to an updated fleet) waits.
    offered = await secretstore.offer_move(rt)
    await rt.reconciler.act([])
    assert rt.engine.get(offered.id).state == JobState.AWAITING_APPROVAL


async def fail(rt, job, error="OpenBao cannot be reached (ConnectError)", minutes_ago=60):
    """The setup job as it is after its second step failed, `minutes_ago`."""
    from datetime import UTC, datetime, timedelta

    from opstend.core.jobs import JobState, StepState

    job = rt.engine.get(job.id)
    job.state = JobState.FAILED
    job.steps[1].state, job.steps[1].error = StepState.FAILED, error
    job.updated_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    job.created_at = job.updated_at - timedelta(minutes=2)
    rt.store.put("job", job.id, job.model_dump(mode="json"))


async def test_openbao_setup_is_tried_three_times_then_one_incident_asks_a_person(rt, bao):
    # Found live: a failing setup was tried again every 15 minutes for six hours, each time
    # approved anew, and the wizard had said there was nothing to do.
    from opstend.core.jobs import JobState

    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    for n in range(3):
        await secretstore.ensure(rt)
        job = secretstore.setting_up(rt)
        assert job is not None and job.state == JobState.SCHEDULED, n  # automatic
        assert secretstore.attempts_incident(rt) is None
        await fail(rt, job, minutes_ago=60 - n)
    # The fourth is not started by itself: one job waits for a person, one incident says why.
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None and job.state == JobState.AWAITING_APPROVAL
    assert job.approved_by is None
    incident = secretstore.attempts_incident(rt)
    assert incident is not None and incident.job_id == job.id
    assert incident.state == "waiting"
    assert "3 times" in incident.detail and "ConnectError" in incident.detail
    assert "3 times" in job.reason
    # Looking again makes no second job and keeps one incident.
    await secretstore.ensure(rt)
    assert len([j for j in rt.engine.list(open_only=True) if j.target == secretstore.TARGET]) == 1
    # A person's retry that fails starts a new run: the next try is automatic again.
    await rt.engine.approve(job.id, "ada")
    await fail(rt, job, minutes_ago=30)
    await secretstore.ensure(rt)
    again = secretstore.setting_up(rt)
    assert again is not None and again.state == JobState.SCHEDULED


async def test_a_failed_openbao_setup_waits_before_its_next_try(rt, bao):
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    await fail(rt, job, minutes_ago=0)
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None  # ten minutes later at the earliest
    await fail(rt, job, minutes_ago=11)
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is not None


async def test_a_declined_retry_is_not_offered_again_by_itself(rt, bao):
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    for n in range(3):
        await secretstore.ensure(rt)
        await fail(rt, secretstore.setting_up(rt), minutes_ago=60 - n)
    await secretstore.ensure(rt)
    offered = secretstore.setting_up(rt)
    await rt.engine.reject(offered.id, "ada")
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None  # Settings, Secrets offers it again


async def test_with_your_own_openbao_nothing_is_installed(rt, bao):
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="external", unseal="external"))
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None
    assert not [w for w in rt.store.list("workload") if w.get("adapter") == "openbao"]


async def test_openbao_goes_to_a_healthy_member_at_home_with_room(rt, bao):
    from opstend.workloads.models import Workload

    live(rt)
    found = rt.adapters()["openbao"]
    w = Workload(id="openbao", name="OpenBao", adapter="openbao",
                 services=[], resources={"cpus": 0.5, "memory_mb": 128})  # fmt: skip
    host, why = secretstore.choose_host(rt, w, found)
    assert host and not why
    node = next(n for n in rt.store.list("node") if n.get("host_id") == host)
    assert node["state"] == "healthy"
    # At another site only when nothing at home fits.
    for n in rt.store.list("node"):
        rt.store.put("node", n["id"], {**n, "labels": {**n.get("labels", {}), "external": "yes"}}
                     if n.get("host_id") == host else n)  # fmt: skip
    assert secretstore.choose_host(rt, w, found)[0] != host
    # No node healthy: no host, and the reason.
    for n in rt.store.list("node"):
        rt.store.put("node", n["id"], {**n, "state": "down"})
    host, why = secretstore.choose_host(rt, w, found)
    assert host is None and why


async def test_without_a_host_the_slot_says_why_and_installs_wait(rt, bao):
    live(rt)
    for h in rt.store.list("host"):
        rt.store.delete("host", h["id"])
    await secretstore.save(rt, secretstore.Settings(provider="managed"))
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None
    kind, sentence, _ = secretstore.slot_state(rt)
    assert kind == "none" and "No host" in sentence
    from opstend.secrets import NotReady

    with pytest.raises(NotReady, match="No host"):
        rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")


async def test_a_fresh_node_writes_nothing_for_openbao_before_it_is_set_up(rt, bao):
    # A node waiting for its first account, or to join a cluster, keeps its store empty:
    # what it wrote would stand in the way of joining.
    live(rt)
    for user in rt.store.list("user"):
        await rt.write({"op": "delete", "kind": "user", "id": user["id"]})
    assert rt.fresh()
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None
    assert not rt.store.meta(secretstore.OFFERED)
    assert not rt.store.meta(secretstore.SETUP_PROBLEM)


async def test_an_updated_fleet_keeps_working_and_is_offered_the_move_once(rt, bao):
    from opstend.core.jobs import JobState

    live(rt)
    doc = rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")
    assert "sealed" in doc  # before the move, as before the update
    await rt.write({"op": "put", "kind": "secret", "id": "wiki-pw", "data": doc})
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None and job.state == JobState.AWAITING_APPROVAL  # a person decides
    assert "1 secret moves" in job.reason
    await rt.engine.reject(job.id, "ada")
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None  # offered once; Settings offers it again
    assert rt.vault.reveal("wiki-pw") == "hunter2-long"


async def test_a_node_on_the_previous_release_keeps_reading_the_built_in_store_until_it_is_updated(
    rt, bao, monkeypatch
):
    """A rolling update: the previous release reads OpenBao only for applications, and only
    once the slot is active. So nothing moves while a node that keeps the cluster's data
    still runs it; until then every secret stays where that node reads it."""
    from opstend.core.models import Node, NodeState

    live(rt)
    rt.raft.voters = ["node-a", "node-c"]
    monkeypatch.setattr(rt.config.node, "id", "node-a")

    def nodes(c_features):  # two controllers next to the demo's machines
        for name, features in (("a", [*FEATURES]), ("c", c_features)):
            node = Node(id=f"node-{name}", name=name, address="x", state=NodeState.HEALTHY,
                        features=list(features))  # fmt: skip
            rt.store.put("node", node.id, node)

    nodes(c_features=[f for f in FEATURES if f != secretstore.FEATURE])  # c: not updated yet
    app = rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")
    key = rt.vault.seal("zorec-key", "sk-provider-key", label="x", owner="zorec/openai")
    for doc in (app, key):
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is None, "no move is offered while c runs the old release"
    with pytest.raises(RuntimeError, match="c"):
        await secretstore.setup(rt, "ada")
    with pytest.raises(RuntimeError, match="c"):
        await secretstore.move(rt, "openbao")
    assert "Update OpsTend on these nodes first: c." in secretstore.overview(rt)["problem"]
    # c reads every secret as it always did: sealed with the data key it holds.
    for doc_id, value in (("wiki-pw", "hunter2-long"), ("zorec-key", "sk-provider-key")):
        stored = rt.store.get("secret", doc_id)
        assert "sealed" in stored and rt.vault.open(doc_id, stored["sealed"]) == value
    # Once c is updated, the move is offered.
    nodes(c_features=[*FEATURES])
    await secretstore.ensure(rt)
    assert secretstore.setting_up(rt) is not None


async def test_the_move_is_all_or_nothing(rt, bao, monkeypatch):
    values = {}
    for n in range(4):
        doc = rt.vault.seal(f"app{n}-pw", f"value-{n}-long", label="x", owner=f"workload/app{n}")
        await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
        values[doc["id"]] = f"value-{n}-long"
    await managed(rt)
    real, writes = bao.__call__, []

    def flaky(request):
        if request.method == "POST" and "/opstend/data/apps/" in request.url.path:
            writes.append(request.url.path)
            if len(writes) == 3:
                return httpx.Response(500, json={"errors": ["disk full"]})
        return real(request)

    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(flaky))
    secretstore._clients.clear()
    with pytest.raises(openbao.Unavailable):
        await secretstore.move(rt, "openbao")
    # Nothing changed here, nothing is left there, every value is readable.
    assert all("sealed" in rt.store.get("secret", k) for k in values)
    assert not [k for k in bao.kv if k.startswith("apps/app")]
    assert not secretstore.load(rt).active
    assert all(rt.vault.reveal(k) == v for k, v in values.items())


async def test_services_secrets_move_too_but_access_data_stays(rt, bao):
    own = {"notifications-token": "notifications", "offsite:password": "offsite",
           "vpn-key": "vpn/site", "totp-ada": "user/ada"}  # fmt: skip
    for sid, owner in own.items():
        doc = rt.vault.seal(sid, "value-long", label="x", owner=owner)
        await rt.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
    for sid, owner in {"zorec-cloud": "zorec/cloud", "vulnerability-data-key":
                       "vulnerability-data"}.items():  # fmt: skip
        doc = rt.vault.seal(sid, "value-long", label="x", owner=owner)
        await rt.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
    await managed(rt)
    await secretstore.move(rt, "openbao")
    assert bao.kv["services/zorec/cloud/zorec-cloud"] == "value-long"
    assert rt.store.get("secret", "vulnerability-data-key")["held"] == HELD_OUTSIDE
    for sid in own:
        assert "sealed" in rt.store.get("secret", sid), sid
    # What opens OpenBao stays here too.
    assert "sealed" in rt.store.get("secret", secretstore.CREDENTIALS)
    titles = {a["purpose"] for a in secretstore.overview(rt)["access_data"]}
    assert {"notify", "restore OpenBao", "reach hosts", "sign in", "open OpenBao"} <= titles
    # No node may read the secrets of services.
    rules = secretstore.node_policy(rt, "node-nuc-c")
    granted = [line for line in rules.splitlines() if '"deny"' not in line]
    assert not any("services/" in line for line in granted)


async def test_the_passwords_of_backups_stay_built_in_so_restoring_never_needs_openbao(rt, bao):
    # Found live: the move took them along, OpenBao's own among them, so OpenBao's backups
    # could only be opened with OpenBao.
    from opstend.workloads import backups

    for app in ("wiki", "openbao"):
        sid = backups.key_id(app)
        doc = rt.vault.inside(sid, f"repo-{app}-long", label="backups", owner="backups")
        await rt.write({"op": "put", "kind": "secret", "id": sid, "data": doc})
    await managed(rt)
    await secretstore.move(rt, "openbao")
    for app in ("wiki", "openbao"):
        assert "sealed" in rt.store.get("secret", backups.key_id(app)), app
        assert rt.vault.reveal(backups.key_id(app)) == f"repo-{app}-long"
    assert not [d for d in secretstore.movable(rt) if d.get("owner") == "backups"]
    titles = {a["purpose"] for a in secretstore.overview(rt)["access_data"]}
    assert "restore backups" in titles


async def test_openbao_is_reached_at_its_new_address_after_a_recovery(rt, bao):
    settings = await managed(rt)
    rt.store.put("workload", "openbao", {"id": "openbao", "adapter": "openbao", "name": "OpenBao",
                                          "host_id": "linux:nuc-c"})  # fmt: skip
    await secretstore.save(rt, settings.model_copy(update={"workload": "openbao"}))
    changed = secretstore.follow(rt, "openbao")
    assert changed["address"] == "https://10.20.10.13:8200"
    await rt.secrets_action("secrets.follow", {"workload": "openbao"})
    assert secretstore.load(rt).address == "https://10.20.10.13:8200"
    assert secretstore.follow(rt, "openbao") is None  # nothing more to change
    assert secretstore.follow(rt, "wiki") is None  # not OpenBao
    assert secretstore.client(rt).pinned


def test_a_pinned_certificate_is_trusted_at_any_address_and_nothing_else(tmp_path):
    """OpenBao keeps its certificate when it is recovered on another host: OpsTend trusts
    exactly that certificate, whatever address it answers at.
    """
    import socket
    import ssl
    import threading

    from opstend import webtls

    cert, key = webtls.make(["10.9.9.9"])  # not the address it is reached at
    (tmp_path / "c.pem").write_bytes(cert)
    (tmp_path / "k.pem").write_bytes(key)
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.minimum_version = ssl.TLSVersion.TLSv1_2
    server.load_cert_chain(tmp_path / "c.pem", tmp_path / "k.pem")
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve():
        for _ in range(3):
            conn, _ = listener.accept()
            try:
                with server.wrap_socket(conn, server_side=True):
                    pass
            except (ssl.SSLError, OSError):
                pass

    threading.Thread(target=serve, daemon=True).start()

    def connects(client):
        try:
            with (
                socket.create_connection(("127.0.0.1", port), timeout=5) as raw,
                client.ssl_context().wrap_socket(raw, server_hostname="127.0.0.1"),
            ):
                return True
        except ssl.SSLError:
            return False

    address = f"https://127.0.0.1:{port}"
    for client in (
        openbao.Client(address, cert.decode(), pinned=True),
        openbao.Client(address, ""),
    ):
        assert client.ssl_context().minimum_version >= ssl.TLSVersion.TLSv1_2  # no TLS 1.0/1.1
    assert connects(openbao.Client(address, cert.decode(), pinned=True))
    assert not connects(openbao.Client(address, cert.decode()))  # the name is checked
    other, _ = webtls.make(["127.0.0.1"])
    assert not connects(openbao.Client(address, other.decode(), pinned=True))
    listener.close()


async def test_a_job_waits_for_openbao_and_says_why(rt, bao, monkeypatch):
    backend = live(rt)
    await managed(rt)
    await secretstore.move(rt, "openbao")
    doc = rt.vault.seal("broker-pw", "pw-long-enough", label="x", owner="workload/broker")
    await rt.write({"op": "put", "kind": "secret", "id": doc["id"], "data": doc})
    rt.store.put("workload", "broker", {"id": "broker", "name": "Broker", "host_id": "linux:a",
                                         "secrets": {"MQTT_PASSWORD": "broker-pw"}})  # fmt: skip
    said = []

    async def progress(job_id, text):
        said.append(str(text))
        bao.sealed = False  # OpsTend unsealed it meanwhile

    backend.progress = progress
    backend.secrets_poll = 0
    bao.sealed = True
    await backend._secrets_first("broker", "job-1")
    assert said and "Waiting for OpenBao" in said[0]


async def test_openbao_down_is_an_incident_that_says_what_happens(rt, bao, monkeypatch):
    await managed(rt)
    await secretstore.move(rt, "openbao")
    rt.demo = False
    assert secretstore.trouble(rt) is None

    def down(request):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(openbao, "TRANSPORT", httpx.MockTransport(down))
    reason, who = secretstore.trouble(rt)
    assert "cannot be reached" in reason and who == "opstend"
    # Found live: in German the reason stayed English inside the translated incident.
    from opstend import i18n

    meta = i18n.capture({"reason": reason})["reason"]
    assert i18n.render(meta, "de") != str(reason)
    # A person stopped it in OpsTend: it stays stopped (also through a restart of its
    # machine), so OpsTend does not claim to restart it, and a person starts it again.
    doc = rt.store.get("workload", "openbao") or {"id": "openbao", "adapter": "openbao"}
    await rt.write(followed({"op": "put", "kind": "workload", "id": "openbao",
                             "data": {**doc, "state": "stopped", "keep_stopped": True}}))  # fmt: skip
    reason, who = secretstore.trouble(rt)
    assert who == "stopped"


def test_the_built_in_store_is_no_choice_for_applications(bao):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        client.headers["x-csrf-token"] = client.get("/api/session").json()["csrf"]
        for answer in (
            client.post("/api/secrets/move", json={"to": "builtin"}),
            client.delete("/api/secrets/openbao"),
        ):
            assert answer.status_code == 409
            assert "own access data" in answer.json()["detail"]


async def left_over(rt, bao):
    """A new OpsTend whose setup job meets the OpenBao of an earlier installation: its
    volume stayed on the host. Returns the job and what its second step raised."""
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    assert job is not None
    bao.initialized = True
    planned = secretstore.Settings.model_validate(job.steps[1].params["settings"])
    with pytest.raises(RuntimeError) as raised:
        await secretstore.initialize(rt, planned)
    return job, raised.value


async def test_a_leftover_openbao_volume_is_named_with_what_a_person_can_do(rt, bao):
    job, exc = await left_over(rt, bao)
    host = rt.store.get("host", job.steps[0].params["host"])["name"]
    said = str(exc)
    assert f"OpenBao on {host}" in said
    assert "podman volume export opstend-openbao-data --output opstend-openbao-data.tar" in said
    assert "podman volume rm --force opstend-openbao-data" in said
    assert "deletes nothing" in said and "your own OpenBao or Vault" in said


async def test_what_follows_a_leftover_volume_points_to_the_one_place(rt, bao):
    from opstend import i18n
    from opstend.core.jobs import JobState, StepState
    from opstend.secrets import NotReady

    job, exc = await left_over(rt, bao)
    job = rt.engine.get(job.id)
    job.state = JobState.FAILED
    job.steps[1].state, job.steps[1].error = StepState.FAILED, str(exc)
    job.steps[1].i18n = i18n.capture({"error": exc.args[0]})
    rt.store.put("job", job.id, job.model_dump(mode="json"))
    # Settings, Secrets says all of it; everything else says where to read it.
    assert "podman volume rm" in secretstore.overview(rt)["not_ready"]
    with pytest.raises(NotReady) as refused:
        rt.vault.seal("wiki-pw", "hunter2-long", label="x", owner="workload/wiki")
    for follows in (str(refused.value), secretstore.not_ready(rt)):
        assert "Settings, Secrets" in follows and "podman" not in follows
    # Cleaned up, the job can be made again, and this time it sets OpenBao up.
    bao.initialized = False
    again = await secretstore.setup(rt, "ada")
    planned = secretstore.Settings.model_validate(again.steps[1].params["settings"])
    await secretstore.initialize(rt, planned)
    assert bao.initialized and not bao.sealed


def _deployed(rt, wid):
    """What the job's first step leaves behind: the application had data on its host."""
    doc = rt.store.get("workload", wid)
    rt.store.put("workload", wid, {**doc, "has_data": True})


async def test_setting_up_again_after_a_leftover_volume_does_not_ask_for_its_data(rt, bao):
    # The person removed the volume as told: it never held this installation's data,
    # so the next job must not refuse to start OpenBao because it is gone.
    job, _ = await left_over(rt, bao)
    wid = job.steps[0].params["workload"]
    _deployed(rt, wid)
    from opstend.core.jobs import JobState

    job = rt.engine.get(job.id)
    job.state = JobState.FAILED
    rt.store.put("job", job.id, job.model_dump(mode="json"))
    bao.initialized = False
    await secretstore.setup(rt, "ada")
    assert rt.store.get("workload", wid)["has_data"] is False


async def test_setting_up_again_keeps_the_data_of_an_openbao_opstend_set_up(rt, bao):
    # OpsTend holds the AppRole of this OpenBao: a volume that is gone now is a loss,
    # and nothing may start it empty.
    live(rt)
    await secretstore.save(rt, secretstore.Settings(provider="managed", chosen_by="ada"))
    await secretstore.ensure(rt)
    job = secretstore.setting_up(rt)
    wid = job.steps[0].params["workload"]
    await secretstore.initialize(
        rt, secretstore.Settings.model_validate(job.steps[1].params["settings"])
    )
    _deployed(rt, wid)
    from opstend.core.jobs import JobState

    job = rt.engine.get(job.id)
    job.state = JobState.FAILED
    rt.store.put("job", job.id, job.model_dump(mode="json"))
    await secretstore.setup(rt, "ada")
    assert rt.store.get("workload", wid)["has_data"] is True


# -- a virtual machine made while a job runs (#934) -------------------------------------
# No round of the leader runs in these tests: what grants the access is the job itself.


@pytest.mark.parametrize("runtime", ["libvirt-vm", "proxmox-vm"])
async def test_a_first_install_into_a_new_machine_reads_its_secret(rt, bao, monkeypatch, runtime):
    log, backend = await two_nodes(rt, monkeypatch, volumes=False)
    w = rt.store.get("workload", "reader")
    rt.store.put("workload", "reader", w | {"runtime": runtime, "state": "draft"})

    async def guests(op, params):
        assert op == "make" and not reads("node-b")  # the machine joins without a right
        return {"host": "linux:b", "guest": {"kind": runtime, "host": "linux:b"}}

    backend.guests = guests
    rt.registry._actions["workload.deploy"] = FunctionAction(
        "workload.deploy", "x", describe=lambda p: "",
        execute=lambda p, ctx: backend.call("workload.deploy", p),
    )  # fmt: skip
    job = await run_job(rt, "workload.deploy", workload="reader", host="linux:a")
    assert f"b: read {AT}" in log, job.steps[0].error
    assert reads("node-b") and not reads("node-a")


async def relocation(rt, monkeypatch, name, inside):
    """Run the job of `name` with `inside` standing for the move itself."""
    _log, backend = await two_nodes(rt, monkeypatch, volumes=False)
    side = SimpleNamespace(host_id="linux:a", runner=backend.linux["linux:a"].runner)
    monkeypatch.setattr(relocate_job, "side_of", lambda rt, host: (side, None))
    monkeypatch.setattr(relocate_job, "refusal", lambda *a: "")
    monkeypatch.setattr(relocate_job.Relocate, "_target", lambda *a: None)
    monkeypatch.setattr(relocate_job.Relocate, "_offered", lambda *a: [])
    monkeypatch.setattr(relocate, "relocate", inside)
    action = relocate_job.Relocate(rt)

    async def preview(params, ctx):
        return name

    monkeypatch.setattr(action, "preview", preview)
    rt.registry._actions[name] = action
    return action


@pytest.mark.parametrize("moves", [True, False])
async def test_a_move_into_a_machine_reads_there_and_the_old_host_loses_the_right(
    rt, bao, monkeypatch, moves
):
    seen = []

    async def inside(w, *a, placed, **kw):
        await placed("linux:b")
        seen.append((reads("node-b"), reads("node-a")))
        if not moves:
            raise RuntimeError("broke")
        doc = w.model_dump(mode="json") | {"host_id": "linux:b", "runtime": "libvirt-vm"}
        rt.store.put("workload", w.id, doc)
        return relocate.Relocation(
            workload=w.id, from_runtime="podman", to_runtime="libvirt-vm",
            from_host="linux:a", to_host="linux:b", before=w.model_dump(mode="json"),
        )  # fmt: skip

    await relocation(rt, monkeypatch, "workload.relocate", inside)
    job = await run_job(rt, "workload.relocate", workload="reader", runtime="libvirt-vm")
    assert seen == [(True, True)], job.steps[0].error
    assert (reads("node-b"), reads("node-a")) == ((True, False) if moves else (False, True))


async def test_the_way_back_reads_at_the_old_place_before_it_is_switched(rt, bao, monkeypatch):
    seen = []

    async def go_back(record, w, *a, **kw):
        seen.append(reads("node-b"))
        raise RuntimeError("broke")

    _log, backend = await two_nodes(rt, monkeypatch, volumes=False)
    w = rt.store.get("workload", "reader")
    record = relocate.Relocation(
        workload="reader", from_runtime="podman", to_runtime="libvirt-vm",
        from_host="linux:b", to_host="linux:a", state=relocate.State.HELD, before=w,
    )  # fmt: skip
    rt.store.put(relocate.KIND, "reader", record.model_dump(mode="json"))
    side = SimpleNamespace(host_id="linux:a", runner=backend.linux["linux:a"].runner)
    monkeypatch.setattr(relocate_job, "side_of", lambda rt, host: (side, None))
    monkeypatch.setattr(relocate, "go_back", go_back)
    action = relocate_job.Back(rt)

    async def preview(params, ctx):
        return "back"

    monkeypatch.setattr(action, "preview", preview)
    rt.registry._actions["workload.relocate_back"] = action
    job = await run_job(rt, "workload.relocate_back", workload="reader")
    assert seen == [True], job.steps[0].error
    assert not reads("node-b") and reads("node-a")


async def test_the_right_of_a_place_counts_only_for_the_job_that_said_it(rt, bao, monkeypatch):
    await two_nodes(rt, monkeypatch, volumes=False)
    await secretstore.makes_ready(rt, "j1", "reader", "linux:b")
    assert not reads("node-b")  # no such job runs
    step = {"action": "workload.relocate", "state": "running", "params": {"workload": "reader"}}
    rt.store.put("job", "j2", {"id": "j2", "state": "running", "steps": [step]})
    await secretstore.keep_nodes(rt)
    assert not reads("node-b")
    rt.store.put("job", "j1", {"id": "j1", "state": "running", "steps": [step]})
    await secretstore.keep_nodes(rt)
    assert reads("node-b")
