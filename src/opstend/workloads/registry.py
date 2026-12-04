"""Ask a container registry which versions of an image exist.

Used to correct a model that guessed a version, and to find application updates.
Only public registries over HTTPS: every address is checked to be a public one, and
redirects are not followed, so an image name cannot point OpsTend into your network.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urljoin, urlsplit

import httpx

DOCKER_HUB_API = "registry-1.docker.io"
MANIFESTS = ", ".join(
    [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
)
MAX_PAGES = 40
# 1, 1.2, v1.2.3 and the same with a suffix such as -alpine.
VERSION = re.compile(r"v?(\d{1,6}(?:\.\d{1,6}){0,3})(-[A-Za-z][A-Za-z0-9.]*)?")


class RegistryError(RuntimeError):
    pass


def image_parts(ref: str) -> tuple[str, str, str]:
    """(registry, repository, suffix) of an image reference. The suffix is ':tag',
    '@digest' or, for an image pinned by digest that still names its version,
    ':tag@digest': the tag says which version it is, the digest what is pulled.
    """
    name, digest = ref, ""
    if "@" in name:
        name, _, found = name.partition("@")
        digest = "@" + found
    tag = ""
    last = name.rsplit("/", 1)[-1]
    if ":" in last:
        name, _, found = name.rpartition(":")
        tag = ":" + found
    first, _, rest = name.partition("/")
    if rest and ("." in first or ":" in first or first == "localhost"):
        registry, repository = first, rest
    else:
        registry, repository = "docker.io", name
    if registry in ("index.docker.io", DOCKER_HUB_API):
        registry = "docker.io"
    if registry == "docker.io" and "/" not in repository:
        repository = "library/" + repository
    return registry, repository, tag + digest


def tag_and_digest(suffix: str) -> tuple[str, str]:
    """('tag', 'sha256:…') of a suffix from `image_parts`; either may be empty."""
    tag, _, digest = suffix.partition("@")
    return tag.removeprefix(":"), digest


def public_name(registry: str) -> bool:
    """Whether a registry name can be a public one at all."""
    host = registry.split(":")[0]
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False
    except ValueError:
        pass
    return "." in host and not host.endswith((".local", ".lan", ".internal", ".home.arpa"))


async def resolves_publicly(host: str) -> bool:
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(found) and all(ipaddress.ip_address(item[4][0]).is_global for item in found)


Allowed = Callable[[str], Awaitable[bool]]


class Registry:
    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        allowed: Allowed = resolves_publicly,
    ) -> None:
        self.transport = transport
        self.allowed = allowed

    async def _check(self, url: str) -> None:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or not public_name(parts.hostname)
            or not await self.allowed(parts.hostname)
        ):
            raise RegistryError(f"{parts.hostname or url} is not a public registry")

    async def _token(self, client: httpx.AsyncClient, challenge: str) -> str:
        fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = fields.pop("realm", "")
        if not challenge.lower().startswith("bearer") or not realm:
            raise RegistryError("the registry wants a sign-in")
        await self._check(realm)
        params = {k: v for k, v in fields.items() if k in ("service", "scope")}
        response = await client.get(realm, params=params)
        if response.status_code != 200:
            raise RegistryError("the registry wants a sign-in")
        data = response.json()
        return str(data.get("token") or data.get("access_token") or "")

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        headers: dict[str, str],
    ) -> httpx.Response:
        await self._check(url)
        response = await client.request(method, url, headers=headers)
        if response.status_code == 401:
            token = await self._token(client, response.headers.get("www-authenticate", ""))
            headers["Authorization"] = f"Bearer {token}"
            response = await client.request(method, url, headers=headers)
        return response

    def _base(self, image: str) -> tuple[str, str]:
        registry, repository, suffix = image_parts(image)
        host = DOCKER_HUB_API if registry == "docker.io" else registry
        if not re.fullmatch(r"[a-z0-9]+([._/-]+[a-z0-9]+)*", repository):
            raise RegistryError("this is not an image name")
        return f"https://{host}/v2/{repository}", suffix

    async def tags(self, image: str) -> list[str]:
        base, _ = self._base(image)
        found: list[str] = []
        headers: dict[str, str] = {}
        url: str | None = f"{base}/tags/list?n=1000"
        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                for _page in range(MAX_PAGES):
                    if url is None:
                        break
                    response = await self._request(client, "GET", url, headers)
                    if response.status_code != 200:
                        raise RegistryError(f"listing versions returned {response.status_code}")
                    found += [str(t) for t in response.json().get("tags") or []]
                    following = re.search(
                        r"<([^>]+)>;\s*rel=\"next\"", response.headers.get("link", "")
                    )
                    url = urljoin(url, following.group(1)) if following else None
        except (httpx.HTTPError, ValueError) as exc:
            raise RegistryError(f"the registry did not answer ({type(exc).__name__})") from exc
        return found

    async def digest(self, image: str) -> str:
        """The digest a tag points to right now (of the multi-architecture index)."""
        base, suffix = self._base(image)
        tag, _ = tag_and_digest(suffix)
        if not tag:
            raise RegistryError("a tag is needed")
        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                response = await self._request(
                    client, "HEAD", f"{base}/manifests/{tag}", {"Accept": MANIFESTS}
                )
        except httpx.HTTPError as exc:
            raise RegistryError(f"the registry did not answer ({type(exc).__name__})") from exc
        value = response.headers.get("docker-content-digest", "")
        if response.status_code != 200 or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
            raise RegistryError(f"no such version ({response.status_code})")
        return value


def parse_version(tag: str) -> tuple[tuple[int, ...], str] | None:
    """((1, 2, 3), '-alpine') for version tags, None for names such as latest."""
    match = VERSION.fullmatch(tag)
    if not match:
        return None
    return tuple(int(part) for part in match.group(1).split(".")), match.group(2) or ""


def newest(tags: list[str], limit: int = 15) -> list[str]:
    """The newest version tags, plain ones before variants, without release candidates."""
    ranked = []
    for tag in tags:
        parsed = parse_version(tag)
        if parsed and not re.match(r"-(rc|alpha|beta|pre|dev|nightly)", parsed[1], re.I):
            numbers, suffix = parsed
            # Date-like tags (20240101) are not versions of the software.
            if numbers[0] < 10000:
                ranked.append((numbers, not suffix, tag))
    ranked.sort(reverse=True)
    return [item[-1] for item in ranked[:limit]]
