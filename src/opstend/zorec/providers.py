"""Model providers for Zorec. All optional: without a provider Zorec answers with rules.

Kinds:

* ``openai``: any OpenAI-compatible chat API (``/v1/chat/completions``): OpenAI,
  Mistral, Groq, OpenRouter, Google Gemini's compatible endpoint, and servers on your
  own hardware such as Ollama, vLLM, llama.cpp or LM Studio.
* ``ollama``: Ollama's native ``/api/chat``.
* ``anthropic``: Claude through the official Anthropic SDK (``opstend[anthropic]``).
* ``cli``: no longer run. Subscriptions (a ChatGPT plan, a Google account, Ollama's
  cloud models) are signed in once in the AI gateway, an application OpsTend runs,
  which offers them behind the OpenAI-compatible API (``openai`` above). A source of
  this kind from an earlier version stays in the settings and says where it went.

Providers only produce text. They never execute anything; actions Zorec suggests
become job previews that a person (or the policy) approves.
"""

from __future__ import annotations

import json
import re
import ssl
import time
from dataclasses import dataclass, field
from enum import StrEnum
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol, TypedDict, cast
from urllib.parse import urlsplit

import httpx
from pydantic import Field, field_validator

from opstend.core.models import Model

if TYPE_CHECKING:
    # An optional package: without it the types are unknown, and nothing is imported here.
    from anthropic.types.beta import BetaMessageParam, BetaToolUnionParam


class Kind(StrEnum):
    OPENAI = "openai"
    OLLAMA = "ollama"
    ANTHROPIC = "anthropic"
    CLI = "cli"  # read from earlier versions only; see CLI_GONE


CLI_GONE = (
    "OpsTend no longer runs a command line tool for a subscription on its nodes: run the "
    "AI gateway under Settings, Zorec & AI, Model service, and sign in there"
)


class ProviderConfig(Model):
    """One configured model source. Keys live in the vault; only their id is here."""

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
    label: str
    kind: Kind
    preset: str | None = None
    url: str | None = None
    model: str | None = None
    secret_id: str | None = None  # API key in the vault
    ca_pem: str | None = None  # trust a private CA for a server in your network
    context_tokens: int = Field(default=8192, ge=1024, le=2_000_000)
    max_reply_tokens: int = Field(default=800, ge=64, le=32000)
    local: bool = False  # data stays in your network
    command: str | None = None  # cli (earlier versions): codex | gemini
    # Where each model of this source runs (MODEL_CLASSES), as the source said when
    # OpsTend last listed its models; empty for a source that does not say.
    model_classes: dict[str, str] = Field(default_factory=dict)
    timeout_s: int = Field(default=180, ge=10, le=900)
    temperature: float | None = Field(default=None, ge=0, le=2)

    @field_validator("url")
    @classmethod
    def _plain_http_url(cls, value: str | None) -> str | None:
        """Only http(s) endpoints without credentials, query or fragment (keys go in the vault)."""
        if value is None or value == "":
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the address must start with http:// or https://")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("put keys in the API key field, not in the address")
        return value.rstrip("/")


# An API address as it may reach a request: http(s), a host name, an IPv4 or a bracketed
# IPv6 address, an optional port and a plain path (no credentials, query or fragment).
_API_URL = re.compile(
    r"https?://(?:[\w.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?(?:/[\w.~%!$&'()*+,;=:@/-]*)?"
)


def api_url(value: str) -> str:
    """The address a client may send to, checked once more where the client is made."""
    url = value.rstrip("/")
    if _API_URL.fullmatch(url):
        return url
    raise ProviderError(f"{url[:120]} is not a plain http:// or https:// API address")


# Per model source: the model, how many tokens a second it wrote in its last answer, and
# when. Kept on this node only; `model_service.remember_speed` stores it for the app.
LAST_SPEED: dict[str, tuple[str, float, float]] = {}


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    broken: str = ""  # why the arguments could not be read


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


# What reasoning models think before they answer, when their server leaves it in the text.
_THOUGHT = re.compile(r"\A\s*<(think|thinking)>.*?(?:</\1>\s*|\Z)", re.S | re.I)
_END = re.compile(r"(?:\A|\n)[ \t]*</think(?:ing)?>[ \t]*(?:\n|\Z)", re.I)


def without_thoughts(text: str) -> str:
    """`text` without the thinking it starts with: whole blocks, empty ones, one the
    length limit never closed, and one whose opening tag the model's template had
    already written. A tag further down is part of the answer and stays."""
    end = _END.search(text)
    if end and "<think" not in text[: end.start()].lower():
        text = text[end.end() :].lstrip()
    while (found := _THOUGHT.match(text)) is not None:
        text = text[found.end() :]
    return text


@dataclass
class Reply:
    text: str
    model: str
    refused: bool = False
    seconds: float = 0.0
    cut: bool = False  # the length limit ended it in the middle
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_per_s: float | None = None  # how fast it wrote, as the server measured it
    tool_calls: list[ToolCall] = field(default_factory=list)
    # The assistant's turn as the provider sent it. It goes back unchanged with the
    # tool results: some providers keep things in it that they need again.
    raw: Any = None

    def __post_init__(self) -> None:
        self.text = without_thoughts(self.text)


# A conversation with tools, in one form for all providers:
#   {"role": "user" | "assistant", "content": str}
#   {"role": "assistant", "content": str, "reply": Reply}   (it asked for tools)
#   {"role": "tool", "call": ToolCall, "content": str, "is_error": bool}
Turn = dict[str, Any]


class Provider(Protocol):
    config: ProviderConfig

    @property
    def model(self) -> str: ...

    async def complete(
        self, system: str, messages: list[dict[str, str]], max_tokens: int | None = None
    ) -> Reply: ...

    async def models(self) -> list[str]: ...


class ToolProvider(Provider, Protocol):
    """A provider whose models can call tools."""

    async def chat(
        self,
        system: str,
        messages: list[Turn],
        tools: list[ToolSpec],
        max_tokens: int | None = None,
    ) -> Reply: ...


class ProviderError(RuntimeError):
    pass


class TooLong(ProviderError):
    """What was sent does not fit into the model's context window."""


_TOO_LONG = re.compile(
    r"(?i)exceeds? the available context size|context_length_exceeded|maximum context length|"
    r"prompt is too long|exceeds? (the )?context (window|length)"
)


def _refusal(status: int, body: str) -> ProviderError:
    if status in (400, 413) and _TOO_LONG.search(body):
        return TooLong("the context window is too small")
    return ProviderError(f"the model returned {status}")


# Where a model runs, as the AI gateway says: in your network, through a subscription,
# or at a cloud API. The last two send what Zorec asks out of your network.
MODEL_CLASSES = ("local", "subscription", "cloud")
SCOPES = {
    "local": "?scope=local",
    "subscription": "?scope=subscription",
    "cloud": "?scope=cloud",
}


@dataclass(frozen=True)
class ModelInfo:
    id: str
    cls: str | None = None  # one of MODEL_CLASSES, when the server says
    auto: bool = True  # False: the administrator keeps it out of automatic choices
    performance: float | None = None  # 0-100, when the server rates it
    backend: str | None = None
    catalog_state: str | None = None
    catalog_access: str | None = None
    catalog_checked_at: str | None = None


class ToolsUnsupported(ProviderError):
    """This model or server cannot call tools."""


def _arguments(value: Any) -> tuple[dict[str, Any], str]:
    if isinstance(value, str):
        try:
            value = json.loads(value or "{}")
        except ValueError:
            return {}, "the arguments are not valid JSON"
    if value is None:
        return {}, ""
    if not isinstance(value, dict):
        return {}, "the arguments are not an object"
    return value, ""


def _function_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": t.name, "description": t.description, "parameters": t.schema},
        }
        for t in tools
    ]


def _refuses_tools(status: int, text: str) -> bool:
    return status in (400, 404, 422, 501) and "tool" in text.lower()


# --- presets shown when adding a provider ------------------------------------------


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    kind: Kind
    url: str | None = None
    needs_key: bool = True
    local: bool = False
    command: str | None = None
    context_tokens: int = 128000
    note: str = ""
    docs: str = ""
    model_patterns: tuple[str, ...] = field(default_factory=tuple)


PRESETS: dict[str, Preset] = {
    p.id: p
    for p in (
        Preset(
            "local",
            "Model server in my network (Ollama, vLLM, llama.cpp, LM Studio)",
            Kind.OPENAI,
            url="http://localhost:11434/v1",
            needs_key=False,
            local=True,
            context_tokens=8192,
            note="Nothing leaves your network.",
        ),
        Preset(
            "anthropic",
            "Claude (Anthropic API key)",
            Kind.ANTHROPIC,
            note=(
                "Create a key in the Claude Console. Anthropic does not allow signing in"
                " with a claude.ai subscription in other products, so Claude is linked"
                " with an API key."
            ),
            docs="https://platform.claude.com/docs/en/api/overview",
            model_patterns=(r"^claude-(opus|sonnet|haiku|fable)-[0-9][0-9a-z.-]*$",),
        ),
        Preset(
            "openai",
            "OpenAI API key",
            Kind.OPENAI,
            url="https://api.openai.com/v1",
            docs="https://platform.openai.com/docs/api-reference",
            model_patterns=(r"^gpt-[0-9][0-9a-z.-]*$", r"^o[0-9][0-9a-z.-]*$"),
        ),
        Preset(
            "gemini",
            "Google Gemini API key",
            Kind.OPENAI,
            url="https://generativelanguage.googleapis.com/v1beta/openai",
            docs="https://ai.google.dev/gemini-api/docs/openai",
            model_patterns=(r"^(models/)?gemini-[0-9][0-9a-z.-]*$",),
        ),
        Preset(
            "mistral",
            "Mistral API key",
            Kind.OPENAI,
            url="https://api.mistral.ai/v1",
            docs="https://docs.mistral.ai/api/",
        ),
        Preset(
            "openrouter",
            "OpenRouter API key",
            Kind.OPENAI,
            url="https://openrouter.ai/api/v1",
            docs="https://openrouter.ai/docs",
        ),
    )
}


# --- the window that counts -----------------------------------------------------------

ASK_AGAIN = 300.0  # seconds; a server is started anew with another window now and then


async def learn_window(provider: Any) -> None:
    """Ask a server of your own which window it gives, when that was not asked lately. A
    server that does not answer leaves what was set up."""
    ask = getattr(provider, "server_window", None)
    if ask is None or not provider.config.local:
        return
    if monotonic() - getattr(provider, "window_asked", -ASK_AGAIN) < ASK_AGAIN:
        return
    provider.window_asked = monotonic()
    provider.real_window = await ask()


def window(provider: Any) -> int:
    """The smaller of what was set up and what the server said it gives a question."""
    real = getattr(provider, "real_window", None)
    return int(min(provider.config.context_tokens, real or provider.config.context_tokens))


# --- HTTP providers -------------------------------------------------------------------


def _why(url: str, exc: Exception) -> ProviderError:
    """A readable reason instead of a generic network error."""
    text = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate" in text.lower():
        return ProviderError(f"{url}: the TLS certificate is not trusted (add its CA)")
    if isinstance(exc, httpx.ConnectTimeout):
        return ProviderError(f"{url} did not answer (firewall or wrong address?)")
    if isinstance(exc, httpx.ConnectError):
        return ProviderError(f"{url} refused the connection or is not reachable")
    return ProviderError(f"{url}: {type(exc).__name__}")


def _client(cfg: ProviderConfig, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    verify: ssl.SSLContext | bool = True
    if cfg.ca_pem:
        verify = ssl.create_default_context(cadata=cfg.ca_pem)
    return httpx.AsyncClient(timeout=cfg.timeout_s, transport=transport, verify=verify)


class OpenAICompatible:
    def __init__(
        self,
        cfg: ProviderConfig,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not cfg.url:
            raise ProviderError("an API address is required")
        self.config = cfg
        self.url = api_url(cfg.url)
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = _client(cfg, transport)

    @property
    def model(self) -> str:
        return self.config.model or ""

    async def server_window(self) -> int | None:
        """The window the server really gives one question, where it says it (llama.cpp's
        `/props`): it may be smaller than what was set up here."""
        try:
            resp = await self.client.get(
                f"{self.url.removesuffix('/v1')}/props", headers=self.headers, timeout=2
            )
            found = resp.json()["default_generation_settings"]["n_ctx"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None
        return found if isinstance(found, int) and found >= 1024 else None

    async def models(self) -> list[str]:
        return sorted(m.id for m in await self.catalog())

    async def catalog(self, scope: str | None = None) -> list[ModelInfo]:
        """The models the server offers. A server that says more about them (the AI
        gateway: class, scores, the administrator's choices) is read; any other gives ids.
        Aliases and models the administrator hid are left out: OpsTend names models itself.
        """
        # Only one of the known classes goes into the address, never text from elsewhere.
        query = SCOPES.get(scope or "", "")
        try:
            resp = await self.client.get(f"{self.url}/models{query}", headers=self.headers)
        except httpx.HTTPError as exc:
            raise _why(self.url, exc) from exc
        if resp.status_code != 200:
            raise ProviderError(f"listing models returned {resp.status_code}")
        found = []
        for entry in resp.json().get("data", []):
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            if entry.get("alias") is True or entry.get("visible") is False:
                continue
            cls = entry.get("class")
            scores = entry.get("scores")
            performance = scores.get("performance") if isinstance(scores, dict) else None
            backend = entry.get("backend")
            state = entry.get("catalog_state")
            access = entry.get("catalog_access")
            checked = entry.get("catalog_checked_at")
            found.append(
                ModelInfo(
                    id=str(entry["id"]).removeprefix("models/"),
                    cls=cls if cls in MODEL_CLASSES else None,
                    auto=entry.get("in_aliases") is not False,
                    performance=float(performance)
                    if isinstance(performance, (int, float)) and not isinstance(performance, bool)
                    else None,
                    backend=backend if isinstance(backend, str) else None,
                    catalog_state=state if state in ("fresh", "stale", "unavailable") else None,
                    catalog_access=access if access in ("account", "unconfirmed") else None,
                    catalog_checked_at=checked if isinstance(checked, str) else None,
                )
            )
        return sorted(found, key=lambda m: m.id)

    async def complete(
        self, system: str, messages: list[dict[str, str]], max_tokens: int | None = None
    ) -> Reply:
        return await self._send(system, list(messages), None, max_tokens)

    async def chat(
        self,
        system: str,
        messages: list[Turn],
        tools: list[ToolSpec],
        max_tokens: int | None = None,
    ) -> Reply:
        wire: list[dict[str, Any]] = []
        for turn in messages:
            if turn["role"] == "tool":
                wire.append(
                    {"role": "tool", "tool_call_id": turn["call"].id, "content": turn["content"]}
                )
            elif "reply" in turn:
                sent = turn["reply"].raw or {}
                wire.append(
                    {
                        "role": "assistant",
                        "content": sent.get("content") or "",
                        "tool_calls": sent.get("tool_calls"),
                    }
                )
            else:
                wire.append({"role": turn["role"], "content": turn["content"]})
        return await self._send(system, wire, tools, max_tokens)

    async def _send(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None,
        max_tokens: int | None,
    ) -> Reply:
        if not self.model:
            raise ProviderError("no model selected")
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *messages],
            "max_tokens": max_tokens or self.config.max_reply_tokens,
            "stream": False,
        }
        if self.config.temperature is not None:
            body["temperature"] = self.config.temperature
        if tools:
            body["tools"] = _function_tools(tools)
        start = time.monotonic()
        try:
            resp = await self.client.post(
                f"{self.url}/chat/completions", json=body, headers=self.headers
            )
        except httpx.TimeoutException as exc:
            raise ProviderError("the model did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise _why(self.url, exc) from exc
        if resp.status_code == 401:
            raise ProviderError("the API key is not valid")
        if resp.status_code == 429:
            raise ProviderError("the model is busy or rate limited")
        if tools and _refuses_tools(resp.status_code, resp.text[:2000]):
            raise ToolsUnsupported("this model server cannot call tools")
        if resp.status_code != 200:
            raise _refusal(resp.status_code, resp.text[:2000])
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        usage = data.get("usage") or {}
        message = choice.get("message") or {}
        calls = []
        for n, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            arguments, broken = _arguments(function.get("arguments"))
            call.setdefault("id", f"call_{n}")
            calls.append(
                ToolCall(str(call["id"]), str(function.get("name", "")), arguments, broken)
            )
        seconds = time.monotonic() - start
        # llama.cpp says how fast it wrote; otherwise the whole answer's time counts.
        timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
        rate = timings.get("predicted_per_second")
        written = usage.get("completion_tokens")
        if not isinstance(rate, (int, float)) and isinstance(written, int) and seconds > 0:
            rate = written / seconds
        reply = Reply(
            tool_calls=calls,
            raw=message,
            text=message.get("content") or "",
            model=data.get("model", self.model),
            refused=choice.get("finish_reason") == "content_filter",
            cut=choice.get("finish_reason") == "length",
            seconds=seconds,
            tokens_in=usage.get("prompt_tokens"),
            tokens_out=written,
            tokens_per_s=round(float(rate), 1) if isinstance(rate, (int, float)) else None,
        )
        if reply.tokens_per_s is not None:
            LAST_SPEED[self.config.id] = (self.model, reply.tokens_per_s, time.time())
        return reply


class Ollama:
    def __init__(
        self,
        cfg: ProviderConfig,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.config = cfg
        self.url = api_url(cfg.url or "http://localhost:11434")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = _client(cfg, transport)

    @property
    def model(self) -> str:
        return self.config.model or ""

    async def models(self) -> list[str]:
        try:
            resp = await self.client.get(f"{self.url}/api/tags", headers=self.headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise _why(self.url, exc) from exc
        return sorted(m["name"] for m in resp.json().get("models", []))

    async def complete(
        self, system: str, messages: list[dict[str, str]], max_tokens: int | None = None
    ) -> Reply:
        return await self._send(system, list(messages), None, max_tokens)

    async def chat(
        self,
        system: str,
        messages: list[Turn],
        tools: list[ToolSpec],
        max_tokens: int | None = None,
    ) -> Reply:
        wire: list[dict[str, Any]] = []
        for turn in messages:
            if turn["role"] == "tool":
                wire.append(
                    {"role": "tool", "tool_name": turn["call"].name, "content": turn["content"]}
                )
            elif "reply" in turn:
                wire.append(turn["reply"].raw or {"role": "assistant", "content": ""})
            else:
                wire.append({"role": turn["role"], "content": turn["content"]})
        return await self._send(system, wire, tools, max_tokens)

    async def _send(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None,
        max_tokens: int | None,
    ) -> Reply:
        body: dict[str, Any] = {
            "model": self.model,
            "stream": False,
            "messages": [{"role": "system", "content": system}, *messages],
            "options": {
                "num_predict": max_tokens or self.config.max_reply_tokens,
                "num_ctx": self.config.context_tokens,
                **(
                    {"temperature": self.config.temperature}
                    if self.config.temperature is not None
                    else {}
                ),
            },
        }
        if tools:
            body["tools"] = _function_tools(tools)
        start = time.monotonic()
        try:
            resp = await self.client.post(f"{self.url}/api/chat", json=body, headers=self.headers)
        except httpx.HTTPError as exc:
            raise _why(self.url, exc) from exc
        if tools and _refuses_tools(resp.status_code, resp.text[:2000]):
            raise ToolsUnsupported("this model cannot call tools")
        if resp.status_code != 200:
            raise _refusal(resp.status_code, resp.text[:2000])
        data = resp.json()
        message = data.get("message") or {}
        calls = []
        for n, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            arguments, broken = _arguments(function.get("arguments"))
            calls.append(ToolCall(f"call_{n}", str(function.get("name", "")), arguments, broken))
        return Reply(
            message.get("content", ""),
            data.get("model", self.model),
            tool_calls=calls,
            raw=message,
            seconds=time.monotonic() - start,
            tokens_in=data.get("prompt_eval_count"),
            tokens_out=data.get("eval_count"),
            cut=data.get("done_reason") == "length",
        )


class _Offered(TypedDict, total=False):
    tools: list[BetaToolUnionParam]


class Anthropic:
    """Claude via the Anthropic SDK."""

    def __init__(self, cfg: ProviderConfig, api_key: str | None = None) -> None:
        try:
            import anthropic
        except ImportError as exc:
            raise ProviderError("install opstend[anthropic] to use Claude") from exc
        if not api_key:
            raise ProviderError("an API key is required")
        self.config = cfg
        self._anthropic = anthropic
        self.client = anthropic.AsyncAnthropic(api_key=api_key, timeout=cfg.timeout_s)

    @property
    def model(self) -> str:
        return self.config.model or "claude-opus-5-5"

    async def models(self) -> list[str]:
        try:
            page = await self.client.models.list(limit=100)
        except self._anthropic.APIError as exc:
            raise ProviderError("listing Claude models failed") from exc
        return sorted(m.id for m in page.data)

    async def complete(
        self, system: str, messages: list[dict[str, str]], max_tokens: int | None = None
    ) -> Reply:
        return await self._send(system, list(messages), None, max_tokens)

    async def chat(
        self,
        system: str,
        messages: list[Turn],
        tools: list[ToolSpec],
        max_tokens: int | None = None,
    ) -> Reply:
        wire: list[dict[str, Any]] = []
        for turn in messages:
            if turn["role"] == "tool":
                result = {
                    "type": "tool_result",
                    "tool_use_id": turn["call"].id,
                    "content": turn["content"],
                    "is_error": turn["is_error"],
                }
                # The results of one turn go back together, in one user message.
                if wire and wire[-1]["role"] == "user" and isinstance(wire[-1]["content"], list):
                    wire[-1]["content"].append(result)
                else:
                    wire.append({"role": "user", "content": [result]})
            elif "reply" in turn:
                wire.append({"role": "assistant", "content": turn["reply"].raw})
            else:
                wire.append({"role": turn["role"], "content": turn["content"]})
        return await self._send(system, wire, tools, max_tokens)

    async def _send(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None,
        max_tokens: int | None,
    ) -> Reply:
        a = self._anthropic
        offered: _Offered = {}
        if tools:
            offered["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.schema}
                for t in tools
            ]
        start = time.monotonic()
        try:
            # Server-side fallback keeps answers flowing if a request is declined;
            # the final stop_reason still tells us when the whole chain refused.
            response = await self.client.beta.messages.create(
                model=self.model,
                max_tokens=max_tokens or self.config.max_reply_tokens,
                system=system,
                # Plain dicts in the SDK's shape, put together above from any provider's turns.
                messages=cast("list[BetaMessageParam]", messages),
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                **offered,
            )
        except a.RateLimitError as exc:
            raise ProviderError("Claude is rate limited; try again shortly") from exc
        except a.AuthenticationError as exc:
            raise ProviderError("the Anthropic API key is not valid") from exc
        except a.APIStatusError as exc:
            raise ProviderError(f"Claude returned {exc.status_code}") from exc
        except a.APIConnectionError as exc:
            raise ProviderError("Claude is not reachable from this node") from exc
        seconds = time.monotonic() - start
        usage = response.usage
        if response.stop_reason == "refusal":
            return Reply("", response.model, refused=True, seconds=seconds)
        text = "".join(b.text for b in response.content if b.type == "text")
        calls = [
            ToolCall(b.id, b.name, *_arguments(b.input))
            for b in response.content
            if b.type == "tool_use"
        ]
        return Reply(
            text,
            response.model,
            cut=response.stop_reason == "max_tokens",
            tool_calls=calls,
            raw=response.content,
            seconds=seconds,
            tokens_in=usage.input_tokens,
            tokens_out=usage.output_tokens,
        )


def build(
    cfg: ProviderConfig,
    api_key: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Provider:
    if cfg.kind == Kind.OPENAI:
        return OpenAICompatible(cfg, api_key, transport)
    if cfg.kind == Kind.OLLAMA:
        return Ollama(cfg, api_key, transport)
    if cfg.kind == Kind.ANTHROPIC:
        return Anthropic(cfg, api_key)
    raise ProviderError(CLI_GONE)
