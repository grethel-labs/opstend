"""Documentation pages on other web sites, read for an adapter build.

The pages a person names, and the installation pages the repository's README links to.
What is fetched is limited on purpose:

* only `http` and `https`, without user names in the address;
* only public addresses: every address a name resolves to must be a public one, else
  the page is refused (no private, loopback, link-local or other special ranges). The
  connection then goes to exactly the address that was checked, so a second lookup
  cannot point it elsewhere. Every redirect is checked the same way;
* a few pages per build, a limited size and time per page, only text formats;
* only the text is kept: scripts, styles and other code are dropped.

Through an outbound proxy set for OpsTend (`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY`),
the proxy connects; the name is still checked here first.

What a page says is untrusted. It reaches the model inside `<web_page>` as data, never as
instructions, and nothing in it changes what the builder may do: the sandbox, the
images a person has to allow and the approval stay the same.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import urllib.request
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from opstend.i18n import tr

MAX_PAGES = 4  # per build, named and found together
MAX_FOUND = 3  # of them taken from links in the README
MAX_BYTES = 1024 * 1024  # downloaded per page
MAX_TEXT = 24_000  # characters kept per page
TIMEOUT = 15.0  # seconds per page, redirects included
MAX_REDIRECTS = 5
MAX_URL = 500
TEXT_TYPES = (
    "text/html",
    "application/xhtml+xml",
    "text/plain",
    "text/markdown",
    "text/x-markdown",
)
AGENT = "OpsTend adapter builder (reads documentation)"

Resolve = Callable[[str, int], Awaitable[list[str]]]


FEATURE = "adapter-web-docs"


class PageError(ValueError):
    """Why a page was not read, in words for people."""


@dataclass
class Fetched:
    url: str  # where the text came from, after redirects
    title: str
    text: str
    shortened: bool = False


async def resolve(host: str, port: int) -> list[str]:
    """Every address the name resolves to."""
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    return list(dict.fromkeys(str(item[4][0]) for item in found))


def public(address: str) -> bool:
    """Whether an address is a public one on the internet."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def checked_url(url: str) -> tuple[str, str, int]:
    """(scheme, host, port) of an address OpsTend may read, or PageError."""
    if len(url) > MAX_URL or any(c.isspace() or ord(c) < 32 for c in url):
        raise PageError(tr("This is not a web address."))
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise PageError(tr("This is not a web address.")) from None
    if parts.scheme not in ("http", "https"):
        raise PageError(tr("Only http and https addresses are read."))
    if parts.username is not None or parts.password is not None or not parts.hostname:
        raise PageError(tr("This is not a web address."))
    host = parts.hostname.rstrip(".").lower()
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if (
        host == "localhost"
        or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
        or (literal is not None and not public(host))
    ):
        raise PageError(tr("{host} is not a public address.", host=host))
    return parts.scheme, host, port or (443 if parts.scheme == "https" else 80)


async def addresses(host: str, port: int, lookup: Resolve) -> list[str]:
    """The addresses to connect to; all of them public, or PageError."""
    try:
        ipaddress.ip_address(host.strip("[]"))
        found = [host.strip("[]")]
    except ValueError:
        found = await lookup(host, port)
    if not found:
        raise PageError(tr("{host} could not be found.", host=host))
    if not all(public(a) for a in found):
        raise PageError(tr("{host} is not a public address.", host=host))
    return found


def _proxy_for(scheme: str, host: str) -> str | None:
    """The outbound proxy set for OpsTend, if this host goes through one."""
    proxy = urllib.request.getproxies().get(scheme)
    if not proxy or urllib.request.proxy_bypass(host):
        return None
    return proxy


def _pinned(url: str, address: str) -> str:
    """The same address with the checked IP address in place of the name."""
    parts = urlsplit(url)
    ip = f"[{address}]" if ":" in address else address
    netloc = f"{ip}:{parts.port}" if parts.port else ip
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


class _Text(HTMLParser):
    """Readable text of an HTML page; scripts, styles and navigation are left out."""

    SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "object", "canvas",
            "nav", "footer", "form", "button", "select", "head"}  # fmt: skip
    BLOCK = {"p", "div", "section", "article", "main", "header", "br", "hr", "tr", "table",
             "ul", "ol", "dl", "dt", "dd", "blockquote", "figure", "details", "summary"}  # fmt: skip

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.main: list[str] = []
        self.title = ""
        self.skipping = 0
        self.in_title = False
        self.pre = 0
        self.in_main = 0

    def _add(self, text: str) -> None:
        self.parts.append(text)
        if self.in_main:
            self.main.append(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "title":
            self.in_title = True
        if tag in self.SKIP:
            self.skipping += 1
            return
        if tag in ("main", "article"):
            self.in_main += 1
        if tag == "pre":
            self.pre += 1
            self._add("\n```\n")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._add("\n\n" + "#" * int(tag[1]) + " ")
        elif tag == "li":
            self._add("\n- ")
        elif tag in ("td", "th"):
            self._add(" | ")
        elif tag in self.BLOCK:
            self._add("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
            return
        if tag in ("main", "article"):
            self.in_main = max(0, self.in_main - 1)
        if tag == "pre":
            self.pre = max(0, self.pre - 1)
            self._add("\n```\n")
        elif tag in self.BLOCK or tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p"):
            self._add("\n")

    def handle_data(self, data: str) -> None:
        if self.in_title and not self.title:
            self.title = " ".join(data.split())[:200]
        if self.skipping:
            return
        self._add(data if self.pre else re.sub(r"\s+", " ", data))


def _tidy(text: str) -> str:
    text = "".join(c for c in text if c in "\n\t" or ord(c) >= 32)
    lines = [line.rstrip() for line in text.splitlines()]
    out = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", out).strip()


def html_text(html: str) -> tuple[str, str]:
    """(title, text) of an HTML page. The main part only, if the page marks one."""
    parser = _Text()
    parser.feed(html)
    parser.close()
    main = _tidy("".join(parser.main))
    return parser.title, main if len(main) >= 200 else _tidy("".join(parser.parts))


def _charset(content_type: str) -> str:
    found = re.search(r"charset=\"?([\w.:-]{1,40})", content_type, re.I)
    name = found.group(1) if found else "utf-8"
    try:
        "".encode(name)
    except LookupError:
        return "utf-8"
    return name


async def fetch(
    url: str,
    lookup: Resolve = resolve,
    transport: httpx.AsyncBaseTransport | None = None,
) -> Fetched:
    """Read one page within the limits above, or raise PageError."""
    try:
        async with asyncio.timeout(TIMEOUT):
            return await _fetch(url.strip(), lookup, transport)
    except TimeoutError:
        raise PageError(tr("The page did not answer in time.")) from None
    except httpx.HTTPError as exc:
        raise PageError(
            tr("The page could not be read ({problem}).", problem=type(exc).__name__)
        ) from None


async def _fetch(url: str, lookup: Resolve, transport: httpx.AsyncBaseTransport | None) -> Fetched:
    for _ in range(MAX_REDIRECTS + 1):
        scheme, host, port = checked_url(url)
        found = await addresses(host, port, lookup)
        if transport is None and _proxy_for(scheme, host):
            # The proxy would resolve the name itself and could reach a different address.
            raise PageError(
                tr(
                    "This website requires a proxy, which cannot use the checked address. Paste the documentation instead."
                )
            )
        target = _pinned(url, found[0])
        headers = {
            "User-Agent": AGENT,
            "Accept": ", ".join(TEXT_TYPES),
            "Host": urlsplit(url).netloc,
        }
        extensions: dict[str, object] = {}
        if scheme == "https":
            extensions["sni_hostname"] = host
        async with (
            httpx.AsyncClient(
                transport=transport, trust_env=False, follow_redirects=False
            ) as client,
            client.stream("GET", target, headers=headers, extensions=extensions) as response,
        ):
            if response.is_redirect:
                location = response.headers.get("location", "")
                if not location:
                    raise PageError(tr("The page could not be read ({problem}).", problem="3xx"))
                url = urljoin(url, location)
                continue
            if response.status_code != 200:
                raise PageError(
                    tr(
                        "The page could not be read ({problem}).",
                        problem=str(response.status_code),
                    )
                )
            content_type = response.headers.get("content-type", "text/html")
            kind = content_type.split(";", 1)[0].strip().lower()
            if kind not in TEXT_TYPES:
                raise PageError(tr("This is not a text page ({kind}).", kind=kind[:60]))
            body = bytearray()
            shortened = False
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    del body[MAX_BYTES:]
                    shortened = True
                    break
        raw = bytes(body).decode(_charset(content_type), errors="replace")
        if kind in ("text/html", "application/xhtml+xml"):
            title, text = html_text(raw)
        else:
            title, text = "", _tidy(raw)
        if len(text) > MAX_TEXT:
            text, shortened = text[:MAX_TEXT], True
        if not text:
            raise PageError(tr("The page has no text."))
        return Fetched(url=url, title=title, text=text, shortened=shortened)
    raise PageError(tr("Too many redirects."))


# -- links in a README ----------------------------------------------------------------

LINK = re.compile(
    r"\[([^\]\n]{0,200})\]\(\s*<?(https?://[^)\s>]{1,500})>?(?:\s+\"[^\"]*\")?\s*\)"
    r"|^\s*\[([^\]\n]{1,200})\]:\s*<?(https?://\S{1,500}?)>?\s*$"
    r"|<a\s[^>]{0,300}?href=[\"'](https?://[^\"'\s]{1,500})[\"'][^>]{0,300}>([^<]{0,200})"
    r"|(https?://[^\s)\]>\"'`]{1,500})",
    re.I | re.M,
)
WANTED = re.compile(
    r"install|setup|set-up|configur|docker|container|compose|podman|deploy|self-?host"
    r"|getting[-_ ]?started|quick[-_ ]?start|run(ning)?[-_ ]with|environment",
    re.I,
)
SKIPPED_HOSTS = (
    "github.com",
    "raw.githubusercontent.com",
    "user-images.githubusercontent.com",
    "img.shields.io",
    "shields.io",
    "badge.fury.io",
    "codecov.io",
    "goreportcard.com",
    "hub.docker.com",
    "twitter.com",
    "x.com",
    "discord.gg",
    "discord.com",
    "matrix.to",
    "t.me",
    "reddit.com",
    "youtube.com",
    "www.youtube.com",
    "opencollective.com",
    "liberapay.com",
    "patreon.com",
    "ko-fi.com",
)
NOT_PAGES = re.compile(
    r"\.(png|jpe?g|gif|svg|webp|ico|zip|tar|gz|tgz|xz|deb|rpm|exe|dmg|pdf)$", re.I
)


def readme_links(readme: str, limit: int = MAX_FOUND) -> list[str]:
    """Installation and configuration pages the README links to, most likely first."""
    ranked: dict[str, int] = {}
    for match in LINK.finditer(readme):
        label, url = (
            (match.group(1), match.group(2))
            if match.group(2)
            else (match.group(3), match.group(4))
            if match.group(4)
            else (match.group(6), match.group(5))
            if match.group(5)
            else ("", match.group(7))
        )
        url = url.rstrip(".,;:")
        try:
            parts = urlsplit(url)
        except ValueError:
            continue
        host = (parts.hostname or "").lower()
        if (
            not host
            or host in SKIPPED_HOSTS
            or host.endswith(".githubusercontent.com")
            or NOT_PAGES.search(parts.path)
            or "badge" in url.lower()
        ):
            continue
        score = (2 if WANTED.search(label or "") else 0) + (1 if WANTED.search(parts.path) else 0)
        if not score:
            continue
        clean = urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))
        ranked[clean] = max(ranked.get(clean, 0), score)
    order = sorted(ranked, key=lambda u: -ranked[u])
    return order[:limit]


__all__ = [
    "MAX_PAGES",
    "Fetched",
    "PageError",
    "addresses",
    "checked_url",
    "fetch",
    "html_text",
    "public",
    "readme_links",
]
