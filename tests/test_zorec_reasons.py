"""What a person reads when a model provider does not work: the provider's reason in
their language, rebuilt from what they entered, never another system's words.
"""

import ast
import logging
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from opstend import i18n
from opstend.api import zorec_api
from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.zorec import providers
from opstend.zorec.providers import ProviderError, ToolsUnsupported
from opstend.zorec.reasons import reason

GENERAL = "The provider did not work. The node's log has the details."
ADDRESS = "https://models.example/v1"


def test_known_reasons_are_told_in_the_readers_language():
    assert reason(ProviderError("the API key is not valid")) == "The API key is not valid."
    assert reason(ToolsUnsupported("this model cannot call tools")) == (
        "This model cannot call tools."
    )
    assert reason(ProviderError("the model returned 503")) == (
        "The model returned HTTP status 503."
    )
    assert reason(ProviderError(f"{ADDRESS} did not answer (firewall or wrong address?)"),
                  ADDRESS) == (f"{ADDRESS} did not answer. Check the firewall and the address.")  # fmt: skip
    assert reason(ProviderError("codex is not installed on this node"), command="codex") == (
        "codex is not installed on this node."
    )
    long = "https://" + "a" * 130 + ".example"
    assert reason(ProviderError(f"{long[:120]} is not a plain http:// or https:// API address"),
                  long) == f"{long[:120]} is not a plain API address with http or https."  # fmt: skip
    assert reason(ProviderError(providers.CLI_GONE)).startswith("OpsTend no longer runs")
    token = i18n.current.set("de")
    try:
        said = i18n.catalog("de")["The API key is not valid."]
        assert reason(ProviderError("the API key is not valid")) == said
    finally:
        i18n.current.reset(token)


def test_other_words_are_logged_and_never_shown(caplog):
    caplog.set_level(logging.WARNING, logger="opstend.zorec")
    leaked = [
        ProviderError("codex: Error: token sk-secret expired at /home/opstend/.codex/auth.json"),
        ProviderError(f"{ADDRESS}: ReadError"),
        ProviderError("the model returned 50x"),
        ProviderError("the model returned 5030"),
        # An address other than the one the provider was given is not repeated.
        ProviderError("https://elsewhere.example did not answer (firewall or wrong address?)"),
    ]
    for exc in leaked:
        assert reason(exc, ADDRESS, "codex") == GENERAL
    assert "sk-secret" in caplog.text and "elsewhere.example" in caplog.text


def _forms() -> list[tuple[int, ast.expr]]:
    """Every reason providers.py can give, as written there."""
    tree = ast.parse(Path(providers.__file__).read_text())
    found = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("ProviderError", "ToolsUnsupported")
            and node.args
        ):
            found.append((node.lineno, node.args[0]))
    return found


def _sample(value: ast.expr) -> str:
    source = ast.unparse(value)
    if "status" in source:
        return "503"
    if "command" in source:
        return "codex"
    if "url" in source:
        return ADDRESS
    return "detail"


# Forms that carry another system's words, which are logged rather than shown.
LOGGED = {
    "{url}: {type(exc).__name__}",
    "{self.config.command}: {tail[0][:200]}",
}


def test_every_reason_providers_give_has_a_text_for_people():
    """A new reason in providers.py needs its text in reasons.py (and the catalogs)."""
    missing = []
    for line, form in _forms():
        if isinstance(form, ast.Constant):
            sample = str(form.value)
        elif isinstance(form, ast.Name) and isinstance(getattr(providers, form.id, None), str):
            sample = getattr(providers, form.id)
        elif isinstance(form, ast.JoinedStr):
            pattern = "".join(
                str(p.value) if isinstance(p, ast.Constant) else "{" + ast.unparse(p.value) + "}"
                for p in form.values
            )
            if pattern in LOGGED:
                continue
            sample = "".join(
                str(p.value) if isinstance(p, ast.Constant) else _sample(p.value)
                for p in form.values
            )
        else:
            missing.append(f"providers.py:{line}: {ast.unparse(form)}")
            continue
        if reason(ProviderError(sample), ADDRESS, "codex") == GENERAL:
            missing.append(f"providers.py:{line}: {sample}")
    assert not missing, "add these to opstend/zorec/reasons.py: " + "; ".join(missing)


@pytest.fixture
def client(monkeypatch):
    calls = {"models": httpx.Response(200, json={"data": [{"id": "m1"}]})}

    def handle(request: httpx.Request) -> httpx.Response:
        found = calls[request.url.path.rsplit("/", 1)[-1]]
        if isinstance(found, Exception):
            raise found
        return found

    monkeypatch.setattr(
        zorec_api,
        "build",
        lambda cfg, key: providers.build(cfg, key, httpx.MockTransport(handle)),
    )
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt), headers={"accept-language": "en"}) as c:
        c.headers["x-csrf-token"] = c.get("/api/session").json()["csrf"]
        c.put("/api/session/lang", json={"lang": "en"})
        c.calls = calls
        yield c


def _test(client):
    provider = {"id": "p", "label": "Models", "kind": "openai", "url": ADDRESS}
    body = {"provider": provider, "api_key": "k"}
    return client.post("/api/zorec/providers/test", json=body).json()


def test_trying_a_provider_tells_why_it_failed(client):
    client.calls["models"] = httpx.Response(503)
    assert _test(client)["error"] == "Listing the models returned HTTP status 503."
    client.calls["models"] = httpx.Response(200, json={"data": [{"id": "m1"}]})
    client.calls["completions"] = httpx.ConnectError("[Errno 111] Connection refused")
    found = _test(client)
    assert found["ok"] is False and found["models"] == ["m1"]
    assert found["error"] == f"{ADDRESS} refused the connection or cannot be reached."
    client.calls["completions"] = httpx.ReadError("in _read at transports.py line 412")
    found = _test(client)
    assert found["error"] == GENERAL and "ReadError" not in str(found)
    client.calls["completions"] = httpx.Response(
        200,
        json={
            "model": "m1",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )
    found = _test(client)
    assert found["ok"] is True and found["error"] is None and found["reply"]["text"] == "OK"


def test_listing_gateway_models_does_not_send_a_completion(client):
    client.calls["models"] = httpx.Response(
        200,
        json={
            "data": [
                {"id": "local-model"},
                {"id": "hidden", "visible": False},
                {
                    "id": "hosted",
                    "backend": "ollama",
                    "catalog_state": "stale",
                    "catalog_access": "unconfirmed",
                    "catalog_checked_at": "2026-12-11T00:00:00Z",
                },
            ],
        },
    )
    client.calls.pop("completions", None)
    found = client.post(
        "/api/zorec/providers/test",
        json={
            "provider": {
                "id": "p",
                "label": "Models",
                "kind": "openai",
                "url": ADDRESS,
                "model": "retired",
            },
            "api_key": "k",
            "list_only": True,
        },
    ).json()
    assert found["ok"] and found["reply"] is None
    assert found["models"] == ["hosted", "local-model"]
    assert found["catalog"] == [
        {
            "id": "hosted",
            "backend": "ollama",
            "state": "stale",
            "access": "unconfirmed",
            "checked_at": "2026-12-11T00:00:00Z",
        },
    ]
