"""Another agent system against a real `opstend demo` over HTTPS: the official MCP client
calls `ask_zorec`, and an A2A client finds Zorec by its Agent Card and hands it a task.
The certificate is trusted the way Hermes Agent's `ssl_verify` does it: this one file.
"""

import asyncio
import datetime
import ipaddress
import os
import socket
import ssl
import subprocess
import sys
import time
from pathlib import Path

import httpx
import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

_WORKER = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))


def free_port() -> int:
    for port in range(26000 + 100 * _WORKER, 26100 + 100 * _WORKER):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
        return port
    raise AssertionError("no free port")


def certificate(folder: Path) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "opstend")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    crt, pem = folder / "tls.crt", folder / "tls.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return crt, pem


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    folder = tmp_path_factory.mktemp("demo")
    crt, key = certificate(folder)
    port = free_port()
    log = (folder / "log").open("w")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "opstend",
            "demo",
            "--listen",
            f"127.0.0.1:{port}",
            "--tls-cert",
            str(crt),
            "--tls-key",
            str(key),
            "--demo-delay",
            "0",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=folder,
    )
    url = f"https://127.0.0.1:{port}"
    trust = ssl.create_default_context(cafile=str(crt))
    try:
        for _ in range(120):
            try:
                if httpx.get(f"{url}/api/i18n", verify=trust, timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        else:
            raise AssertionError((folder / "log").read_text()[-3000:])
        with httpx.Client(base_url=url, verify=trust) as person:
            csrf = person.get("/api/session").json()["csrf"]
            made = person.post(
                "/api/tokens",
                json={"name": "hermes", "role": "operator", "kind": "ai", "days": 1},
                headers={"x-csrf-token": csrf},
            )
            assert made.status_code == 201, made.text
            yield url, made.json()["token"], trust, person
    finally:
        process.terminate()
        process.wait(timeout=20)


async def _mcp(url: str, token: str, trust: ssl.SSLContext, mode: str) -> tuple:
    http = httpx2.AsyncClient(
        headers={"Authorization": f"Bearer {token}"}, verify=trust, timeout=60
    )
    async with http, Client(streamable_http_client(f"{url}/mcp", http_client=http), mode=mode) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        answer = await c.call_tool("ask_zorec", {"question": "Are there updates?"})
        return tools, answer


@pytest.mark.parametrize("mode", ["auto", "legacy"])
def test_an_mcp_client_asks_zorec(demo, mode):
    url, token, trust, person = demo
    tools, answer = asyncio.run(_mcp(url, token, trust, mode))
    assert "ask_zorec" in tools and tools["ask_zorec"].annotations.read_only_hint is False
    assert not answer.is_error, answer.content
    result = answer.structured_content["result"]
    assert "update" in result["text"].lower() and result["mode"] == "read"
    events = person.get("/api/events").json()
    asked = [e for e in events if e["action"] == "zorec.agent"]
    assert asked and asked[0]["actor"] == "ai:hermes" and asked[0]["detail"]["via"] == "mcp"


def test_an_a2a_client_finds_zorec_and_hands_it_a_task(demo):
    url, token, trust, person = demo
    with httpx.Client(verify=trust, timeout=60) as agent:
        card = agent.get(f"{url}/.well-known/agent-card.json").json()
        (interface,) = card["supportedInterfaces"]
        assert interface["url"] == f"{url}/a2a" and interface["protocolBinding"] == "JSONRPC"
        sent = agent.post(
            interface["url"],
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "SendMessage",
                "params": {
                    "message": {
                        "messageId": "m1",
                        "role": "ROLE_USER",
                        "parts": [{"text": "Update everything"}],
                    }
                },
            },
            headers={"Authorization": f"Bearer {token}", "A2A-Version": "1.0"},
        ).json()
    task = sent["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    text, data = task["artifacts"][0]["parts"]
    assert "each waiting until a person approves it in OpsTend" in text["text"]
    (job,) = data["data"]["jobs"]
    # Zorec prepared the rollout; it waits for a person, whom nothing here can replace.
    found = person.get(f"/api/jobs/{job['id']}").json()["job"]
    assert found["state"] == "awaiting_approval" and found["requested_by"] == "ai:hermes"
