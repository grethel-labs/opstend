"""The window that counts is the smaller of what was set up and what the server gives one
question; what does not fit is shortened and said, never silently answered from the rules."""

# ruff: noqa: F811 (the fixture `client` is imported)
import httpx
import pytest

from opstend.zorec import providers
from opstend.zorec.providers import OpenAICompatible, ProviderConfig, Reply, TooLong
from test_zorec_tools import Model, ask, asks, client, config  # noqa: F401


def server(answer, *, local=True, status=200):
    asked = []

    def serve(request):
        asked.append(request.url.path)
        return httpx.Response(status, json=answer)

    cfg = ProviderConfig(
        id="l", label="L", kind="openai", url="http://model:8080/v1", model="m",
        context_tokens=32_768, local=local,
    )  # fmt: skip
    return OpenAICompatible(cfg, transport=httpx.MockTransport(serve)), asked


def says(n_ctx):
    return {"default_generation_settings": {"n_ctx": n_ctx}}


@pytest.mark.parametrize(
    ("answer", "window"),
    [
        (says(16384), 16384),
        (says(65536), 32_768),
        (says("many"), 32_768),
        (says(12), 32_768),
        ({"error": "not found"}, 32_768),
        ([1], 32_768),
    ],
)
async def test_the_smaller_window_counts(answer, window):
    provider, asked = server(answer)
    await providers.learn_window(provider)
    assert providers.window(provider) == window
    assert asked == ["/props"]
    assert provider.config.context_tokens == 32_768  # what was set up stays


async def test_the_server_is_asked_now_and_then_not_for_every_question(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(providers, "monotonic", lambda: now[0])
    provider, asked = server(says(16384))
    for _ in range(3):
        await providers.learn_window(provider)
    assert len(asked) == 1
    now[0] += providers.ASK_AGAIN + 1
    await providers.learn_window(provider)
    assert len(asked) == 2


async def test_only_a_server_of_your_own_is_asked():
    provider, asked = server(says(16384), local=False)
    await providers.learn_window(provider)
    assert asked == [] and providers.window(provider) == 32_768


def test_results_that_do_not_fit_are_shortened_and_said(client):
    sizes = []

    def result(chat):
        return next(len(m["content"]) for m in chat["messages"] if m["role"] == "tool")

    def refuse(chat):
        sizes.append(result(chat))
        raise TooLong("too small")

    def answer(chat):
        sizes.append(result(chat))
        return Reply("Five systems.", "m")

    client.use(Model(asks(("list_systems", {})), refuse, answer))
    got = ask(client, "Tell me about my machines, in detail")
    assert got["text"].startswith("Five systems.") and "shortened" in got["text"]
    before, after = sizes
    assert after < before


def test_an_answer_from_the_rules_says_why_the_model_gave_none(client):
    model = Model(TooLong("too small"))
    client.use(model)
    got = ask(client, "Please install a password manager for us")
    assert got["source"] == "rules" and "context window" in got["text"]


def test_the_server_window_is_learned_for_a_question(client):
    model = Model(Reply("Done.", "m"), cfg=config(context_tokens=200_000, local=True))

    async def server_window():
        return 16384

    model.server_window = server_window
    client.use(model)
    ask(client, "Hello there")
    assert providers.window(model) == 16384
