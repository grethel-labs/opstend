import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from opstend.adapters import freeipa
from opstend.api.app import build_app
from opstend.config import Config, DirectoryConfig
from opstend.runtime import Runtime
from settings_jobs import settled


@pytest.fixture
def trust(tmp_path):
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "IPA test CA")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, algorithm=None)
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    ca_file = tmp_path / "ca.pem"
    ca_file.write_bytes(pem)
    return pem, DirectoryConfig(
        hostname="ipa01.fleet.test",
        address="10.20.30.10",
        ca_file=str(ca_file),
        ca_sha256=hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest(),
    )


async def test_only_pinned_ca_and_bounded_reads(trust, tmp_path):
    pem, config = trust
    secret = tmp_path / "reader"
    secret.write_text("test-only-reader-password")
    secret.chmod(0o600)
    config = config.model_copy(update={"username": "reader", "password_file": str(secret)})
    called = []

    def respond(request):
        assert request.url.host == str(config.address)
        assert request.extensions["sni_hostname"] == config.hostname
        assert request.headers["host"] == config.hostname
        if request.url.path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=pem)
        if request.url.path == "/ipa/session/login_password":
            assert request.content == b"user=reader&password=test-only-reader-password"
            return httpx.Response(200, headers={"set-cookie": "ipa_session=test; Path=/ipa"})
        assert request.headers["cookie"] == "ipa_session=test"
        data = json.loads(request.content)
        called.append(data["method"])
        if data["method"] == "session_logout":
            return httpx.Response(200, json={"result": {}})
        assert data["params"][1] == {"sizelimit": 1000, "pkey_only": True}
        result = {"count": 3, "truncated": data["method"] == "cert_find"}
        return httpx.Response(200, json={"result": result, "error": None})

    connection = freeipa.FreeIPA(config, transport=httpx.MockTransport(respond))
    assert await connection.observe() == {
        "checks": {
            "user_find": 3,
            "group_find": 3,
            "dnszone_find": 3,
            "host_find": 3,
            "cert_find": None,
        }
    }
    assert called == [*freeipa.READS, "session_logout"]


async def test_mismatch_refused_before_any_contact(trust):
    _, config = trust
    config = config.model_copy(update={"ca_sha256": "0" * 64})
    with pytest.raises(freeipa.Unavailable):
        await freeipa.FreeIPA(
            config, transport=httpx.MockTransport(lambda _: pytest.fail("untrusted request"))
        ).observe()


@pytest.mark.parametrize(
    ("choice", "mode", "state"),
    [
        (None, "directory", "waiting"),
        ("own", "own", "waiting"),
        ("disabled", "disabled", "disabled"),
    ],
)
def test_fresh_setup_selects_directory_and_allows_overrides(choice, mode, state, monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(rt, "fresh", lambda: True)
    with TestClient(build_app(rt)) as web:
        body = {"username": "first", "password": "test-only-long-password"}
        if choice is not None:
            body["directory"] = choice
        result = web.post("/api/setup", json=body)
        assert result.status_code == 200
        directory = web.get("/api/directory").json()
        assert directory["mode"] == mode
        assert directory["state"] == state


def test_external_switch_keeps_existing_selection_until_verified(trust, monkeypatch):
    pem, config = trust
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    monkeypatch.setattr(rt, "fresh", lambda: True)

    async def unexpected_contact(_connection):
        pytest.fail("the demo must not contact a real FreeIPA server")

    monkeypatch.setattr(freeipa.FreeIPA, "observe", unexpected_contact)
    request = {
        "hostname": config.hostname,
        "address": str(config.address),
        "ca_pem": pem.decode(),
        "ca_sha256": config.ca_sha256,
    }
    with TestClient(build_app(rt)) as web:
        assert web.put("/api/directory/external", json=request).status_code == 403
        setup = web.post("/api/setup", json={"username": "first", "password": "test-only-password"})
        assert setup.status_code == 200
        headers = {"X-CSRF-Token": setup.json()["csrf"]}
        refused = web.put(
            "/api/directory/external",
            json={**request, "ca_sha256": "0" * 64},
            headers=headers,
        )
        assert refused.status_code == 422
        assert web.get("/api/directory").json()["mode"] == "directory"
        web.headers.update(headers)
        connected = settled(web, web.put("/api/directory/external", json=request))
        assert connected.status_code == 200
        assert connected.json()["mode"] == "own"
        assert connected.json()["state"] == "waiting"


async def test_managed_job_starts_prepared_service_and_retains_realm_on_external_switch(
    trust, tmp_path, monkeypatch
):
    from opstend import directory, directory_setup
    from opstend.adapters.runner import Result
    from opstend.cluster.consensus import Role
    from opstend.config import ManagedDirectoryConfig
    from opstend.core.jobs import JobState

    pem, config = trust
    staged = ManagedDirectoryConfig(**config.model_dump(), realm="FLEET.TEST")
    rt = Runtime(Config(data_dir=str(tmp_path), managed_directory=staged))
    await rt.raft.tick()
    assert rt.raft.role == Role.LEADER
    calls = []

    class Runner:
        async def run(self, argv, **_kwargs):
            calls.append(argv)
            return Result(argv, 0, "", "")

    async def observe(_connection):
        return {"checks": {"dnszone_find": 2}}

    monkeypatch.setattr(rt, "runner_for", lambda _node: Runner())
    monkeypatch.setattr(freeipa.FreeIPA, "observe", observe)
    assert directory_setup.wanted(rt) == []
    await directory.select(rt, "directory")
    assert directory_setup.wanted(rt)[0]["ask"]
    job = await rt.engine.preview(directory_setup.job(rt, "admin"))
    assert not calls
    assert job.state == JobState.AWAITING_APPROVAL
    assert directory_setup.wanted(rt)[0]["key"] == directory_setup.TARGET
    await rt.engine.approve(job.id, "admin", job.fingerprint)
    await rt.dispatch()
    async with asyncio.timeout(5):
        while rt.engine.get(job.id).state not in (
            JobState.SUCCEEDED,
            JobState.FAILED,
            JobState.ROLLED_BACK,
        ):
            await asyncio.sleep(0.01)
    assert rt.engine.get(job.id).state == JobState.SUCCEEDED
    assert calls == [["systemctl", "start", directory_setup.UNIT]]
    assert directory.overview(rt)["checks"] == {"dnszone_find": 2}
    assert directory.describe(rt)[0] == "managed"
    await directory.connect_external(
        rt,
        directory.ExternalConnection(
            hostname="ipa02.fleet.test",
            address="10.20.30.11",
            ca_pem=pem.decode(),
            ca_sha256=config.ca_sha256,
        ),
    )
    assert directory.describe(rt)[0] == "external"
    assert directory.overview(rt)["managed"]["realm"] == "FLEET.TEST"
    await rt.stop()


# --- OpsTend's own account ----------------------------------------------------------------


class FakeIPA:
    """A FreeIPA that records every JSON-RPC call and knows a role and a user, or not."""

    def __init__(self, pem, *, role=False, user=False, admin_ok=True):
        self.pem, self.role, self.user, self.admin_ok = pem, role, user, admin_ok
        self.calls: list[tuple[str, list, dict]] = []
        self.bodies: list[bytes] = []
        self.changed: dict[str, str] = {}

    def __call__(self, request):
        self.bodies.append(request.content)
        path = request.url.path
        if path == "/ipa/config/ca.crt":
            return httpx.Response(200, content=self.pem)
        if path == "/ipa/session/login_password":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            ok = (form["user"] == "admin" and self.admin_ok) or (
                form["user"] == "opstend" and form["password"] == self.changed.get("new")
            )
            if not ok:
                return httpx.Response(401)
            return httpx.Response(200, headers={"set-cookie": f"ipa_session={form['user']}"})
        if path == "/ipa/session/change_password":
            form = dict(x.split("=", 1) for x in request.content.decode().split("&"))
            self.changed = {"old": form["old_password"], "new": form["new_password"]}
            return httpx.Response(200, headers={"X-IPA-Pwchange-Result": "ok"})
        data = json.loads(request.content)
        method, args, opts = data["method"], data["params"][0], data["params"][1]
        self.calls.append((method, args, opts))
        missing = {"error": {"code": 4001, "name": "NotFound", "message": "not found"},
                   "result": None}  # fmt: skip
        if method == "role_show" and not self.role:
            return httpx.Response(200, json=missing)
        if method == "user_show" and not self.user:
            return httpx.Response(200, json=missing)
        if method.endswith("_find"):
            return httpx.Response(
                200, json={"result": {"count": 1, "truncated": False}, "error": None}
            )
        return httpx.Response(200, json={"result": {"result": {}}, "error": None})


async def test_opstend_makes_its_own_account_with_the_named_privileges(trust):
    pem, config = trust
    ipa = FakeIPA(pem)
    connection = freeipa.FreeIPA(config, transport=httpx.MockTransport(ipa))
    password = await connection.ensure_account("admin", "test-only-admin-password")
    methods = [c[0] for c in ipa.calls]
    assert methods[:6] == [
        "role_show", "role_add", "role_add_privilege", "user_show", "user_add",
        "role_add_member",
    ]  # fmt: skip
    # Then what applications' accounts need (see test_uses_directory), and goodbye.
    assert methods[methods.index("session_logout") - 1] == "role_add_member"
    privileges = next(c for c in ipa.calls if c[0] == "role_add_privilege")[2]["privilege"]
    assert sorted(privileges) == sorted(freeipa.PRIVILEGES)
    assert next(c for c in ipa.calls if c[0] == "role_add_member")[2]["user"] == ["opstend"]
    first = next(c for c in ipa.calls if c[0] == "user_add")[2]["userpassword"]
    assert ipa.changed == {"old": first, "new": password}
    assert password != first and len(password) >= 32
    # The administrator's password went only into its own sign-in.
    assert sum(b"test-only-admin-password" in b for b in ipa.bodies) == 1
    # The new account signs in and reads.
    reader = freeipa.FreeIPA(
        config, transport=httpx.MockTransport(ipa), login=("opstend", password)
    )
    assert (await reader.observe())["checks"]["user_find"] == 1


async def test_running_it_again_replaces_the_password_and_keeps_the_role(trust):
    pem, config = trust
    ipa = FakeIPA(pem, role=True, user=True)
    connection = freeipa.FreeIPA(config, transport=httpx.MockTransport(ipa))
    await connection.ensure_account("admin", "test-only-admin-password")
    methods = [c[0] for c in ipa.calls]
    assert "role_add" not in methods and "user_add" not in methods
    assert "user_mod" in methods and "role_add_privilege" in methods


async def test_a_wrong_administrator_password_is_refused(trust):
    pem, config = trust
    ipa = FakeIPA(pem, admin_ok=False)
    connection = freeipa.FreeIPA(config, transport=httpx.MockTransport(ipa))
    with pytest.raises(freeipa.Refused):
        await connection.ensure_account("admin", "wrong")
    assert ipa.calls == []


async def test_the_account_task_keeps_only_opstends_password(trust, tmp_path, monkeypatch):
    from opstend import directory
    from opstend.onboarding.tasks import Tasks

    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = FakeIPA(pem)
    real = freeipa.FreeIPA.__init__

    def via_fake(self, *args, **kwargs):
        real(self, *args, **{**kwargs, "transport": httpx.MockTransport(ipa)})

    monkeypatch.setattr(freeipa.FreeIPA, "__init__", via_fake)
    connection = directory.ExternalConnection(
        hostname=config.hostname, address=str(config.address), ca_pem=pem.decode(),
        ca_sha256=config.ca_sha256,
    )  # fmt: skip
    await directory.connect_external(rt, connection)
    assert directory.overview(rt)["account"] is None
    tasks = Tasks(lambda _event: None)
    task = tasks.start(
        "directory-account", "t",
        lambda progress: directory.make_account(rt, "admin", "test-only-admin-password", progress),
    )  # fmt: skip
    await tasks.wait(task.id)
    assert task.state == "done", task.error
    assert directory.overview(rt)["account"] == "opstend"
    assert directory.overview(rt)["checks"]["user_find"] == 1
    login = directory.account_login(rt)
    assert login is not None and login[1] == ipa.changed["new"]
    sealed = rt.store.get("secret", directory.ACCOUNT_SECRET)
    assert sealed["owner"] == directory.ACCOUNT_OWNER and "sealed" in sealed
    everything = json.dumps([rt.store.list(k) for k in ("directory", "secret", "job")])
    assert "test-only-admin-password" not in everything + json.dumps(task.model_dump(mode="json"))
    assert login[1] not in everything
    # The observation signs in with it from now on.
    await rt.write({"op": "put", "kind": "user", "id": "a", "data": {"id": "a"}})
    await rt.write({"op": "delete", "kind": directory.KIND, "id": directory.OBSERVATION})
    settings = rt.store.get(directory.KIND, directory.SETTINGS)
    settings.pop("verified")
    await rt.write(
        {"op": "put", "kind": directory.KIND, "id": directory.SETTINGS, "data": settings}
    )
    ipa.calls.clear()
    await directory.refresh(rt)
    assert [c[0] for c in ipa.calls][:5] == list(freeipa.READS)
    # Another Directory: the account belongs to the first one.
    await directory.connect_external(
        rt, connection.model_copy(update={"hostname": "ipa02.fleet.test"})
    )
    assert directory.account_login(rt) is None
    await rt.stop()


async def test_the_password_is_replaced_after_thirty_days(trust, tmp_path, monkeypatch):
    from opstend import directory

    pem, config = trust
    rt = Runtime(Config(data_dir=str(tmp_path)))
    await rt.raft.tick()
    ipa = FakeIPA(pem, role=True, user=True)
    real = freeipa.FreeIPA.__init__
    monkeypatch.setattr(
        freeipa.FreeIPA, "__init__",
        lambda self, *a, **k: real(self, *a, **{**k, "transport": httpx.MockTransport(ipa)}),
    )  # fmt: skip
    connection = directory.ExternalConnection(
        hostname=config.hostname, address=str(config.address), ca_pem=pem.decode(),
        ca_sha256=config.ca_sha256,
    )  # fmt: skip
    await directory.connect_external(rt, connection)
    await directory._keep_password(rt, directory.ACCOUNT_SECRET, "first-password")
    await directory._save_account(rt, connection)
    assert not await directory.rotate_account(rt)  # new
    later = datetime.now(UTC) + timedelta(days=31)
    assert await directory.rotate_account(rt, now=later)
    assert ipa.changed["old"] == "first-password"
    assert directory.account_login(rt)[1] == ipa.changed["new"]
    assert rt.store.get("secret", directory.ACCOUNT_NEXT) is None
    await rt.stop()


# What a failed exchange with the Directory looks like, and the words the job must say.
# The first four have no text of their own (`str(exc) == ""`).
SILENT = {
    "no answer in time": (lambda: httpx.ReadTimeout(""), "did not answer within 5 seconds"),
    "connect in time": (lambda: httpx.ConnectTimeout(""), "did not answer within 5 seconds"),
    "deadline": (lambda: TimeoutError(), "did not answer within"),
    "account refused": (lambda: freeipa.Refused(), "did not accept OpsTend's account"),
    "not confirmed": (lambda: freeipa.Unavailable(), "could not be checked"),
    "unreachable": (lambda: httpx.ConnectError("down"), "cannot reach the Directory"),
    "cut off": (lambda: httpx.ReadError(""), "broke off (ReadError)"),
}
