"""Ask a container registry which versions of an image exist.

Used to correct a model that guessed a version, and to find application updates.
Only public registries over HTTPS: every address is checked to be a public one, and
redirects are not followed, so an image name cannot point OpsTend into your network.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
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
MAX_DOCUMENT = 1024 * 1024  # a manifest or an image's configuration is far smaller
MAX_REDIRECTS = 3
# What OpsTend reads of an image's labels and annotations (OCI image spec).
REVISION = "org.opencontainers.image.revision"
# `opstend.adapter`: where in its source repository the image's OpsTend adapter is
# (see opstend.builder.published).
LABELS = (
    "org.opencontainers.image.source",
    "org.opencontainers.image.version",
    REVISION,
    "opstend.adapter",
)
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
        stream: bool = False,
    ) -> httpx.Response:
        """One request, with a token when the registry asks for one. With `stream` the
        body is not read yet: the caller reads it and closes the response."""
        await self._check(url)
        response = await client.send(
            client.build_request(method, url, headers=headers), stream=stream
        )
        if response.status_code == 401:
            await response.aclose()
            token = await self._token(client, response.headers.get("www-authenticate", ""))
            headers["Authorization"] = f"Bearer {token}"
            response = await client.send(
                client.build_request(method, url, headers=headers), stream=stream
            )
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

    async def platform_digest(self, image: str, architecture: str) -> str:
        """Resolve a Linux manifest without pulling or changing a tag on the host."""
        base, suffix = self._base(image)
        _, digest = tag_and_digest(suffix)
        digest = digest or await self.digest(image)
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            raise RegistryError("invalid digest")
        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                body = await self._document(
                    client, f"{base}/manifests/{digest}", {"Accept": MANIFESTS}
                )
            if f"sha256:{hashlib.sha256(body).hexdigest()}" != digest:
                raise RegistryError("the manifest does not match its digest")
            manifests = json.loads(body).get("manifests")
            if manifests is None:
                return digest
            for record in manifests:
                platform = record.get("platform") or {}
                candidate = str(record.get("digest") or "")
                if (
                    platform.get("os") == "linux"
                    and platform.get("architecture") == architecture
                    and platform.get("variant")
                    in (None, "", "v8" if architecture == "arm64" else "v1")
                    and re.fullmatch(r"sha256:[0-9a-f]{64}", candidate)
                ):
                    return candidate
        except (httpx.HTTPError, ValueError, AttributeError, TypeError) as exc:
            raise RegistryError("the registry sent an unreadable platform manifest") from exc
        raise RegistryError(f"the image has no linux/{architecture} manifest")

    async def _document(
        self, client: httpx.AsyncClient, url: str, headers: dict[str, str]
    ) -> bytes:
        """A manifest or a blob, at most `MAX_DOCUMENT` bytes. A registry may send a
        blob from elsewhere (Docker Hub from its content network): a redirect is followed
        only to another public address, and without the registry's token.
        """
        response = await self._request(client, "GET", url, dict(headers), stream=True)
        try:
            for _hop in range(MAX_REDIRECTS):
                if response.status_code not in (301, 302, 303, 307, 308):
                    break
                await response.aclose()
                url = urljoin(url, response.headers.get("location", ""))
                await self._check(url)
                response = await client.send(client.build_request("GET", url), stream=True)
            if response.status_code != 200:
                raise RegistryError(f"reading the image returned {response.status_code}")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_DOCUMENT:
                    raise RegistryError("the registry sent too much")
            return bytes(body)
        finally:
            await response.aclose()

    async def labels(self, image: str) -> dict[str, str]:
        """The labels and annotations in `LABELS` of an image, by tag or digest: those of
        its multi-architecture index first, then those of the image for linux/amd64 (or
        the first one) and its configuration. A configuration is taken only if its bytes
        match the digest the manifest names.
        """
        base, suffix = self._base(image)
        tag, digest = tag_and_digest(suffix)
        reference = digest or tag
        if not reference:
            raise RegistryError("a tag is needed")
        found: dict[str, str] = {}

        def keep(values: object) -> None:
            if isinstance(values, dict):
                for key in LABELS:
                    value = values.get(key)
                    if isinstance(value, str) and value and key not in found:
                        found[key] = value[:500]

        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                accept = {"Accept": MANIFESTS}
                doc = json.loads(
                    await self._document(client, f"{base}/manifests/{reference}", accept)
                )
                keep(doc.get("annotations"))
                if doc.get("manifests"):
                    images = [
                        m for m in doc["manifests"]
                        if (m.get("platform") or {}).get("os") not in (None, "unknown")
                    ]  # fmt: skip
                    chosen = next(
                        (m for m in images if m["platform"].get("architecture") == "amd64"),
                        images[0] if images else None,
                    )
                    if chosen is None or not re.fullmatch(
                        r"sha256:[0-9a-f]{64}", str(chosen.get("digest"))
                    ):
                        return found
                    doc = json.loads(
                        await self._document(client, f"{base}/manifests/{chosen['digest']}", accept)
                    )
                    keep(doc.get("annotations"))
                config = str((doc.get("config") or {}).get("digest", ""))
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", config):
                    return found
                blob = await self._document(client, f"{base}/blobs/{config}", {})
                if "sha256:" + hashlib.sha256(blob).hexdigest() != config:
                    raise RegistryError("the image's configuration does not match its digest")
                keep((json.loads(blob).get("config") or {}).get("Labels"))
        except httpx.HTTPError as exc:
            raise RegistryError(f"the registry did not answer ({type(exc).__name__})") from exc
        except (ValueError, AttributeError, TypeError) as exc:
            raise RegistryError("the registry sent something unreadable") from exc
        return found

    async def source_revision(self, image: str) -> tuple[str, str] | None:
        """Repository and revision from a manifest pinned by digest.

        For an image index, use annotations for the whole index. One platform's
        configuration is insufficient evidence about the running platform.
        """
        base, suffix = self._base(image)
        _, digest = tag_and_digest(suffix)
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            return None

        def revision(values: object) -> tuple[str, str] | None:
            if not isinstance(values, dict):
                return None
            source, commit = values.get(LABELS[0]), values.get(REVISION)
            if isinstance(source, str) and isinstance(commit, str):
                if 0 < len(source) <= 500 and re.fullmatch(r"[a-fA-F0-9]{40}", commit):
                    return source, commit.lower()
            return None

        try:
            async with httpx.AsyncClient(timeout=20, transport=self.transport) as client:
                body = await self._document(
                    client, f"{base}/manifests/{digest}", {"Accept": MANIFESTS}
                )
                if f"sha256:{hashlib.sha256(body).hexdigest()}" != digest:
                    return None
                manifest = json.loads(body)
                found = revision(manifest.get("annotations"))
                if found or "manifests" in manifest:
                    return found
                config = (manifest.get("config") or {}).get("digest", "")
                if not isinstance(config, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", config):
                    return None
                blob = await self._document(client, f"{base}/blobs/{config}", {})
                if f"sha256:{hashlib.sha256(blob).hexdigest()}" != config:
                    return None
                return revision((json.loads(blob).get("config") or {}).get("Labels"))
        except (RegistryError, httpx.HTTPError, ValueError, AttributeError, TypeError):
            return None


_ADAPTED = re.compile(r"^(.*)\+zorec\.(\d{1,4})$")


def adapted(version: str) -> tuple[str, int]:
    """("1.4.0", 2) for "1.4.0+zorec.2", an adapter version Zorec adapted in a review
    (`workloads.reviews.adapt`); (version, 0) for any other."""
    found = _ADAPTED.match(version or "")
    return (found.group(1), int(found.group(2))) if found else (version or "", 0)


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
