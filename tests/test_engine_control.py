"""The client of an engine's control API, against the contract of
docs/design-model-table.md ("Interfaces")."""

import asyncio
import json

import httpx
import pytest

from opstend.engine_control import Control, ControlError, active_of, model_of


def _control(handler):
    return Control("https://10.0.0.5:9446", "k3y", "", httpx.MockTransport(handler))


def test_requests_follow_the_contract():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers["authorization"],
                     json.loads(request.content or b"null")))  # fmt: skip
        if request.url.path == "/control/v1/active":
            return httpx.Response(200, json={"id": "b", "profile": "fast", "loaded_s": 71})
        if request.method == "POST":
            return httpx.Response(202, json={"id": "b", "state": "downloading", "pinned": {}})
        if request.method == "DELETE":
            return httpx.Response(200, json={"id": "a", "deleted": True})
        return httpx.Response(
            200, json={"active": {"id": "a", "profile": "long"}, "models": [{"id": "a"}]}
        )

    c = _control(handler)
    listed = asyncio.run(c.models())
    assert active_of(listed) == ("a", "long") and model_of(listed, "a") == {"id": "a"}
    assert asyncio.run(c.add({"id": "b"}))["state"] == "downloading"
    assert asyncio.run(c.activate("b", "fast"))["loaded_s"] == 71
    asyncio.run(c.delete("a"))
    assert [s[:2] for s in seen] == [
        ("GET", "/control/v1/models"),
        ("POST", "/control/v1/models"),
        ("POST", "/control/v1/active"),
        ("DELETE", "/control/v1/models/a"),
    ]
    assert all(s[2] == "Bearer k3y" for s in seen)
    assert seen[1][3] == {"entry": {"id": "b"}}
    assert seen[2][3] == {"id": "b", "profile": "fast"}


@pytest.mark.parametrize("status", [409, 422, 507])
def test_a_refusal_says_the_engines_reason(status):
    def handler(request):
        return httpx.Response(status, json={"error": "no room", "stage": "check"})

    with pytest.raises(ControlError) as caught:
        asyncio.run(_control(handler).add({"id": "b"}))
    assert caught.value.status == status and "no room" in str(caught.value)


def test_an_engine_that_does_not_answer_is_status_zero():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ControlError) as caught:
        asyncio.run(_control(handler).models())
    assert caught.value.status == 0


def test_discovery_requests_follow_the_contract():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content or b"null")))
        return httpx.Response(202, json={"state": "refreshing"})

    c = _control(handler)
    asyncio.run(c.refresh_discovery())
    asyncio.run(c.admit("o/r", "a" * 40, ["m.gguf"]))
    assert [s[:2] for s in seen] == [
        ("POST", "/control/v1/discovery/refresh"),
        ("POST", "/control/v1/admission"),
    ]
    assert seen[1][2] == {"repository": "o/r", "revision": "a" * 40, "files": ["m.gguf"]}
