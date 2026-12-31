"""A browser that asked for notifications keeps getting them after OpsTend came back from its
copy outside (#1132). The push service is played here; that a real browser shows the
notification is not tested."""

import asyncio
import base64
import json
import logging
from datetime import timedelta

import httpx
import pytest

from opstend import notify, webpush
from opstend.cluster.enrollment import ClusterCA
from opstend.cluster.node import Identity
from opstend.config import Config
from opstend.core.store import Store
from opstend.disaster import archive, rebuild
from opstend.runtime import Runtime
from opstend.secrets import DataKey, Vault
from test_disaster import NOBODY, a_payload
from test_notify import incident
from test_webpush import Browser, verify_vapid

ENDPOINT = "https://push.example.net/push/abc"
DATA_KEY = b"k" * 32  # the one `a_payload` carries


def the_copy(browser: Browser, pem: str) -> dict:
    """OpsTend's state with one subscribed browser, through the sealed file and back."""
    before = Store(":memory:")
    vault = Vault(before, DataKey(DATA_KEY))
    sealed = vault.seal(webpush.VAPID_SECRET, pem, label="Web Push key", owner="notifications")
    before.put("secret", webpush.VAPID_SECRET, sealed)
    sub = webpush.Subscription(
        ENDPOINT, webpush.b64(browser.public), webpush.b64(browser.auth), "anna",
        "https://opstend.home.example",
    )  # fmt: skip
    before.put(webpush.KIND, sub.id, {**sub.__dict__, "id": sub.id})
    payload = a_payload(ClusterCA.create("home"))
    payload["state"]["docs"]["job"] = {}  # its jobs are stubs no round can read
    for kind, docs in before.dump()["docs"].items():
        payload["state"]["docs"][kind] = docs
    code, public = archive.new_kit()
    return archive.open_copy(archive.seal(payload, public), code)


async def recovered(tmp_path, payload: dict) -> tuple[Runtime, "asyncio.Task[None]"]:
    rebuild.restore(tmp_path, payload, address="127.0.0.1", cluster_port=0, network=NOBODY)
    rt = Runtime(
        Config.model_validate(
            {
                "node": {"id": "node-a", "name": "a", "address": "127.0.0.1"},
                "data_dir": str(tmp_path),
                "listen": {"web": "127.0.0.1:0", "cluster": "127.0.0.1:0"},
            }
        )
    )
    task = asyncio.create_task(rt.raft.run())
    for _ in range(100):
        if rt.raft.role == "leader":
            break
        await asyncio.sleep(0.05)
    assert rt.raft.role == "leader" and Identity(tmp_path).exists
    await rt.write(
        {
            "op": "meta",
            "key": "incidents",
            "value": json.dumps(
                [
                    {
                        **incident(),
                        "since": "2026-01-01T00:00:00+00:00",
                        "updated_at": "2026-01-01T00:00:00+00:00",
                    }
                ]
            ),
        }
    )
    return rt, task


@pytest.mark.parametrize("status", [201, 404, 410, 500])
async def test_a_subscribed_browser_is_reached_after_recovery(
    status, tmp_path, monkeypatch, caplog
):
    browser, pem = Browser(), webpush.new_key()
    received: list[httpx.Request] = []

    def push_service(request: httpx.Request) -> httpx.Response:
        received.append(request)
        return httpx.Response(status)

    send = webpush.send

    async def over_the_played_service(sub, message, key) -> None:
        await send(sub, message, key, transport=httpx.MockTransport(push_service))

    monkeypatch.setattr(webpush, "send", over_the_played_service)
    monkeypatch.setattr(notify, "SETTLE", timedelta(0))
    caplog.set_level(logging.DEBUG)

    rt, task = await recovered(tmp_path, the_copy(browser, pem))
    try:
        await rt._notify()
        assert [str(r.url) for r in received][:1] == [ENDPOINT]
        # Signed with the very key the browser subscribed with, and only it can read it.
        header = received[0].headers["authorization"]
        verify_vapid(header, ENDPOINT)
        assert header.endswith(f"k={webpush.public_key(pem)}")
        assert json.loads(browser.decrypt(received[0].content))["title"]
        # One the push service says is gone is forgotten, as in normal running.
        assert bool(rt.store.list(webpush.KIND)) is (status not in (404, 410))
    finally:
        task.cancel()

    written = caplog.text.encode() + b"".join(p.read_bytes() for p in tmp_path.glob("audit.db*"))
    secret_lines = [line for line in pem.splitlines() if not line.startswith("-----")]
    for secret in (*secret_lines, webpush.b64(browser.auth), base64.b64encode(DATA_KEY).decode()):
        assert secret.encode() not in written
