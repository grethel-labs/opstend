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
        connected = web.put("/api/directory/external", json=request, headers=headers)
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
