"""The secrets slot with OpenBao: setting it up, where secrets go, unsealing, moving."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import openbao, secretstore
from opstend.api.app import build_app
from opstend.cluster import datakey
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.secrets import HELD_OUTSIDE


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
            allowed = any(
                key.startswith(line.split('"')[1].removeprefix("opstend/data/").rstrip("*"))
                and need in line
                for line in rules.splitlines()
                if line.startswith("path")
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

    async def write(command):
        runtime.store.apply(command)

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
    with pytest.raises(openbao.Unavailable, match="sealed"):
        rt.vault.reveal("wiki-pw")


def test_the_api_takes_an_external_openbao_after_trying_it(monkeypatch, bao):
    bao.initialized, bao.sealed = True, False
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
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

    plan = [
        Command(
            ["podman", "secret", "create", "--replace", "x", "-"], "store", stdin_secret="wiki-pw"
        )
    ]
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
    plan = [
        Command(
            ["podman", "secret", "create", "--replace", "x", "-"], "store", stdin_secret="wiki-pw"
        )
    ]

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

    async def run(self, argv, *, check=True, input_data=None, timeout=None, env=None):
        from opstend.adapters.runner import Result

        line = " ".join(argv)
        self.log.append(f"{self.host}: {line}")
        if self.fail and self.fail in line:
            raise RuntimeError("boom")
        out = ""
        if "IDMappings" in line:
            out = json.dumps({"UidMap": ["0:100000:65536"]})
        elif "State.Running" in line:
            out = "".join(f"{n} true\n" for n in argv[4:])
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
    from types import SimpleNamespace

    from opstend.actions import LiveBackend
    from opstend.cluster.consensus import Role
    from opstend.core.jobs import FunctionAction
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
