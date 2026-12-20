"""The person's address behind a public entry (`opstend.api.forwarded`)."""

from __future__ import annotations

from typing import Any

from opstend.api.forwarded import CACHE_SECONDS, ForwardedFor, person

ENTRY = "10.213.0.2"


def scope(client: str, *forwarded: str, kind: str = "http") -> dict[str, Any]:
    headers = [(b"host", b"opstend.example.org")]
    headers += [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return {"type": kind, "client": (client, 40000), "headers": headers}


async def seen(middleware: ForwardedFor, given: dict[str, Any]) -> Any:
    got: dict[str, Any] = {}

    async def app(s: Any, receive: Any, send: Any) -> None:
        got["client"] = s.get("client")

    middleware.app = app
    await middleware(given, None, None)  # type: ignore[arg-type]
    return got["client"]


def make(entries: Any = lambda: frozenset({ENTRY}), clock: Any = None) -> ForwardedFor:
    return ForwardedFor(lambda s, r, w: None, entries, clock or (lambda: 0.0))  # type: ignore[arg-type,return-value]


def test_the_last_forwarded_address_is_the_one_the_entry_saw():
    assert person("198.51.100.7") == "198.51.100.7"
    assert person("1.2.3.4, 198.51.100.7") == "198.51.100.7"
    assert person(" 2001:db8::1 ") == "2001:db8::1"
    assert person("198.51.100.7, unknown") is None
    assert person("") is None


async def test_a_request_through_the_entry_counts_as_the_persons():
    assert await seen(make(), scope(ENTRY, "198.51.100.7")) == ("198.51.100.7", 0)
    assert await seen(make(), scope(ENTRY, "198.51.100.7", kind="websocket")) == ("198.51.100.7", 0)


async def test_the_header_from_anyone_else_is_ignored():
    # Anyone can send the header; it counts only on requests from an entry's tunnel.
    assert await seen(make(), scope("192.168.1.50", "198.51.100.7")) == ("192.168.1.50", 40000)


async def test_without_a_valid_header_the_entry_keeps_its_own_address():
    assert await seen(make(), scope(ENTRY)) == (ENTRY, 40000)
    assert await seen(make(), scope(ENTRY, "not an address")) == (ENTRY, 40000)


async def test_when_the_entries_cannot_be_read_nobody_is_believed():
    def broken() -> frozenset[str]:
        raise RuntimeError("store")

    assert await seen(make(broken), scope(ENTRY, "198.51.100.7")) == (ENTRY, 40000)


async def test_the_entries_are_read_again_after_a_while():
    now = [0.0]
    known = [frozenset[str]()]
    middleware = make(lambda: known[0], lambda: now[0])
    assert await seen(middleware, scope(ENTRY, "198.51.100.7")) == (ENTRY, 40000)
    known[0] = frozenset({ENTRY})  # an entry was added
    assert await seen(middleware, scope(ENTRY, "198.51.100.7")) == (ENTRY, 40000)  # cached
    now[0] = CACHE_SECONDS
    assert await seen(middleware, scope(ENTRY, "198.51.100.7")) == ("198.51.100.7", 0)


async def test_lifespan_and_other_scopes_pass_untouched():
    assert await seen(make(), {"type": "lifespan"}) is None
