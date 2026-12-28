"""Services that projects publish for OpsTend, found where they publish them.

A project that runs as an OpsTend service keeps its adapter next to its code
(`integration/opstend/`) and releases it with signed images. OpsTend looks for such
services in **sources** a person chooses (`CatalogSource`):

* **GitHub** (`github`): the public repositories of an organisation or user that carry a
  topic (default `opstend-service`). For each, the release with the highest version (no
  drafts, no pre-release versions such as `1.2.0-rc.1`, whatever GitHub's pre-release flag
  says, so that 0.x releases count): its assets named `opstend-*.yaml`, which a release workflow writes with
  the released images pinned; without such assets the files in `integration/opstend/` at
  the commit of the release tag. Never a branch head.
* **Container images** (`registry`): named image repositories on any public registry
  (ghcr.io, Docker Hub, ...). The newest version tag; the adapter is read from the
  repository and commit the image names in its labels (`org.opencontainers.image.source`,
  `org.opencontainers.image.revision`), at the path in its label `opstend.adapter`, or
  `integration/opstend/adapter.yaml` without one.
* **Docker Hub** (`docker-hub`): the image repositories of a namespace, each read as
  above. Images that point at no adapter are left out without a word.

What is found is **untrusted data**:

* Each file is read with the same rules as an adapter somebody writes
  (`opstend.builder.draft.check`), and builds from source are refused: only published
  images.
* Every image is resolved to the digest its tag points to now, and pinned to it. A digest
  the adapter names already is kept.
* When the image names a GitHub repository, OpsTend asks GitHub for the image's signed
  build record (a Sigstore build provenance attestation) and verifies it: signed by
  GitHub Actions of that repository, about exactly this digest. The result is shown,
  never hidden; an image without one is called unsigned.
* Nothing is installed. A person adds a found service to the catalog as a draft
  (`take`); it then runs in sandboxes only, until its checks passed there and an
  administrator approved it, as every adapter that does not ship with OpsTend.

Every answer is bounded (`MAX_ANSWER`, `MAX_FILE`, counts) and every request has a time
limit. OpsTend connects only to the hosts in `HOSTS` and to public container registries
(see `opstend.workloads.registry`), follows redirects only to GitHub's hosts for release
files, and sends a GitHub token only to `api.github.com`.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote, urljoin, urlsplit

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from opstend import i18n
from opstend.builder import draft
from opstend.core.models import Localized, Stored, utcnow
from opstend.forge import Repository
from opstend.i18n import tr
from opstend.workloads.catalog import Adapter, AdapterStatus
from opstend.workloads.registry import (
    LABELS,
    REVISION,
    Registry,
    RegistryError,
    image_parts,
    newest,
    parse_version,
    public_name,
    tag_and_digest,
)

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.published")

META = "catalog.sources"  # replicated: the sources a person chose
REPORT = "catalog.published"  # replicated: what the last look found
LOOK = "catalog.look"  # replicated: how often the leader looks by itself
TOPIC = "opstend-service"
DEFAULT_OWNER = "grethel-labs"
ADAPTER_LABEL = "opstend.adapter"
SOURCE_LABEL = LABELS[0]  # org.opencontainers.image.source
FOLDER = "integration/opstend"
DEFAULT_PATH = f"{FOLDER}/adapter.yaml"
API = "https://api.github.com"
HUB = "https://hub.docker.com"
ISSUER = "https://token.actions.githubusercontent.com"
IN_TOTO = "application/vnd.in-toto+json"
# Where looking connects to, besides the public container registries images name.
HOSTS = (
    "api.github.com",
    "raw.githubusercontent.com",
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
    "hub.docker.com",
    "tuf-repo-cdn.sigstore.dev",
)
FILE_HOSTS = frozenset({"raw.githubusercontent.com", "github.com"})
ASSET_HOSTS = frozenset({"release-assets.githubusercontent.com", "objects.githubusercontent.com"})
TIMEOUT = 15.0  # seconds for one request
SOURCE_SECONDS = 120.0  # for everything of one source
DEFAULT_HOURS = 6  # the leader looks by itself this often unless a person chose otherwise
LOOK_ROUND = 300.0  # seconds between two questions whether a look is due
MAX_SOURCES = 10
MAX_REPOSITORIES = 20
MAX_IMAGES = 20
MAX_HUB = 10  # Docker Hub counts reading an image's labels as a download
MAX_FILES = 10  # adapter files of one release
MAX_RELEASES = 30  # the newest releases of a repository, of which the highest version counts
MAX_FILE = draft.MAX_REPLY
MAX_ANSWER = 1024 * 1024
MAX_ATTESTATIONS = 5
MAX_FOUND = 60
MAX_TOKEN = 255
MAX_REDIRECTS = 3

OWNER = r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$"
NAMESPACE = r"^[a-z0-9][a-z0-9_-]{1,38}$"
TOPIC_PATTERN = r"^[a-z0-9][a-z0-9-]{0,49}$"
ID = r"^[a-z0-9][a-z0-9-]{0,30}$"
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,99}")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ASSET = re.compile(r"opstend-[A-Za-z0-9_.-]{1,80}\.ya?ml")
ADAPTER_PATH = re.compile(r"[A-Za-z0-9_.-]{1,100}(?:/[A-Za-z0-9_.-]{1,100}){0,7}\.ya?ml")
OWN_ID = re.compile(r"(?m)^id:[ \t]*[\"']?([a-z0-9][a-z0-9-]{0,39})[\"']?[ \t]*(?:#.*)?$")


# -- what a person chooses -------------------------------------------------------------


class SourceKind(StrEnum):
    GITHUB = "github"
    REGISTRY = "registry"
    DOCKER_HUB = "docker-hub"


def image_repository(value: str) -> str:
    """`registry/repository` of an image repository, without tag or digest."""
    text = value.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._:/-]{2,254}", text) or ".." in text:
        raise ValueError(f"{value[:80]} is not an image repository")
    registry, repository, suffix = image_parts(text)
    if suffix:
        raise ValueError("name the image repository without a tag or digest")
    if not public_name(registry) or "/" not in text:
        raise ValueError("name an image repository on a public registry, e.g. ghcr.io/owner/name")
    if not re.fullmatch(r"[a-z0-9]+(?:[._/-][a-z0-9]+)*", repository):
        raise ValueError(f"{value[:80]} is not an image repository")
    return f"{registry}/{repository}"


class CatalogSource(BaseModel):
    """One place where OpsTend looks for services projects publish."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=ID, description="a short name of the source")
    kind: SourceKind = Field(description="github, registry or docker-hub")
    enabled: bool = Field(default=True, description="looked at when OpsTend looks")
    owner: str = Field(
        default="",
        max_length=39,
        description="github: the organisation or user; docker-hub: the namespace",
    )
    topic: str = Field(
        default=TOPIC, max_length=50, description="github: the topic its repositories carry"
    )
    images: list[str] = Field(
        default_factory=list,
        max_length=MAX_IMAGES,
        description="registry: image repositories without tag, e.g. ghcr.io/owner/name",
    )
    follow: bool = Field(
        default=True,
        description="new versions of services approved from here (or shipped with OpsTend "
        "from the same repository) are taken by themselves when their images are signed by "
        "that repository and they may reach nothing more; otherwise an administrator "
        "approves them",
    )
    # The secret holding a GitHub token, set by OpsTend only (never sent to the browser).
    secret_id: str | None = Field(default=None, description="set by OpsTend")

    @field_validator("images")
    @classmethod
    def _images(cls, value: list[str]) -> list[str]:
        out: list[str] = []
        for image in value:
            name = image_repository(image)
            if name not in out:
                out.append(name)
        return out

    @model_validator(mode="after")
    def _complete(self) -> CatalogSource:
        if self.kind == SourceKind.GITHUB:
            if not re.fullmatch(OWNER, self.owner):
                raise ValueError("github: name the organisation or user")
            if not re.fullmatch(TOPIC_PATTERN, self.topic):
                raise ValueError("github: a topic has lowercase letters, digits and dashes")
            self.images = []
        elif self.kind == SourceKind.DOCKER_HUB:
            if not re.fullmatch(NAMESPACE, self.owner):
                raise ValueError("docker-hub: name the namespace (lowercase)")
            self.images, self.secret_id = [], None
        else:
            if not self.images:
                raise ValueError("registry: name at least one image repository")
            self.owner, self.secret_id = "", None
        return self


class Sources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[CatalogSource] = Field(default_factory=list, max_length=MAX_SOURCES)

    @model_validator(mode="after")
    def _unique(self) -> Sources:
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("every source needs its own id")
        return self


def default_sources() -> Sources:
    """What a new fleet looks at: the services of grethel-labs on GitHub."""
    return Sources(
        sources=[CatalogSource(id=DEFAULT_OWNER, kind=SourceKind.GITHUB, owner=DEFAULT_OWNER)]
    )


def load(store: Any) -> Sources:
    raw = store.meta(META)
    if not raw:
        return default_sources()
    try:
        return Sources.model_validate_json(raw)
    except ValueError:
        log.warning("the stored catalog sources are unreadable; using the default")
        return default_sources()


# -- what was found --------------------------------------------------------------------


class Note(Localized):
    text: str


Signature = Literal["verified", "unsigned", "failed", "not_checked"]


class ImageCheck(Localized):
    """One image of a found adapter: pinned by digest, and what its signature says."""

    service: str
    image: str  # as the adapter names it
    pinned: str | None = None  # registry/repository:tag@digest
    source: str | None = None  # the repository the image says it was built from
    signature: Signature = "not_checked"
    signer: str = ""  # the workflow that signed its build record
    detail: str = ""


FollowState = Literal["followed", "waits", "current"]


class Follow(Localized):
    """How a found service relates to the catalog entry it is a version of (see
    `opstend.builder.follow`): `followed` (this version replaced the one in use), `waits`
    (newer, but an administrator approves it first; `reasons` says why) or `current` (the
    catalog has this version)."""

    state: FollowState
    adapter: str  # the catalog id it is a version of
    current: str  # the version in use before (followed, waits) or now (current)
    automatic: bool = False  # followed by OpsTend itself, not approved by a person
    reasons: list[Note] = Field(default_factory=list)


class Found(Localized):
    key: str  # source and adapter: what `take` is given
    source: str
    kind: SourceKind
    adapter: str  # the adapter's own id
    name: str
    version: str
    description: str = ""
    category: str = "other"
    homepage: str | None = None
    provides: list[str] = Field(default_factory=list)
    repository: str | None = None  # https://github.com/owner/name
    release: str | None = None  # the release tag or image tag it was found at
    commit: str | None = None
    file: str  # path in the repository or name of the release asset
    file_url: str  # where a person can read the file
    sha256: str
    images: list[ImageCheck] = Field(default_factory=list)
    problems: list[Note] = Field(default_factory=list)
    asked: str = ""  # the repository path or image it was asked at
    seen_at: datetime | None = None  # the look that last got it as an answer
    notes: list[Note] = Field(default_factory=list)
    builtin_version: str | None = None  # of the adapter with this id OpsTend ships
    newer: bool = False  # a later version than the one OpsTend ships
    follow: Follow | None = None  # a version of an approved or built-in catalog entry


class Earlier(BaseModel):
    """The adapter file a found service had at an older release: the one of an approved
    catalog entry, to recognise it as the project's own adapter (`builder.follow`)."""

    version: str
    release: str
    file: str
    sha256: str
    text: str


class Gap(Localized):
    """Something a source could not be asked about, or a repository that offers nothing."""

    source: str
    subject: str = ""
    text: str
    # It was not an answer (limit, time-out, network): what was found there before stays.
    unanswered: bool = False
    until: datetime | None = None  # when a used-up limit ends, as the source said
    kept_since: datetime | None = None  # the oldest look whose findings are shown still
    quiet: bool = False  # said only when something is kept because of it


class Report(Stored):
    checked_at: datetime | None = None
    found: list[Found] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)


class Unavailable(RuntimeError):
    """An answer OpsTend did not get, with the reason as a person can read it."""

    def __init__(self, text: str, until: datetime | None = None) -> None:
        super().__init__(text)
        self.text = text  # as `tr` made it: told again in each reader's language
        self.until = until


def _limit_end(headers: httpx.Headers) -> datetime | None:
    """When GitHub's limit ends: `retry-after` seconds, or the time of its reset."""
    try:
        if after := headers.get("retry-after"):
            return utcnow() + timedelta(seconds=int(after))
        if reset := headers.get("x-ratelimit-reset"):
            return datetime.fromtimestamp(int(reset), UTC)
    except (ValueError, OverflowError, OSError):
        pass
    return None


# -- reading the web -------------------------------------------------------------------


class Web:
    """GET requests to fixed hosts with time and size limits. The token goes only to
    `api.github.com`; redirects are followed only from GitHub's release downloads to the
    hosts that serve their files."""

    def __init__(self, client: httpx.AsyncClient, token: str = "") -> None:
        self.client = client
        self.token = token

    async def _get(
        self, url: str, limit: int, headers: dict[str, str], params: dict[str, Any] | None = None
    ) -> tuple[int, bytes, httpx.Headers]:
        for hop in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            host = parts.hostname or ""
            allowed = {"api.github.com", "hub.docker.com", *FILE_HOSTS}
            if hop:
                allowed = set(ASSET_HOSTS)
            if parts.scheme != "https" or host not in allowed or parts.port or parts.username:
                raise Unavailable(
                    tr("An answer pointed to {host}, which OpsTend does not ask.", host=host[:80])
                )
            sent = dict(headers)
            if self.token and host == "api.github.com":
                sent["Authorization"] = f"Bearer {self.token}"
            request = self.client.build_request("GET", url, headers=sent, params=params)
            response = await self.client.send(request, stream=True)
            try:
                if response.status_code in (301, 302, 303, 307, 308) and host == "github.com":
                    url, params = urljoin(url, response.headers.get("location", "")), None
                    continue
                body = bytearray()
                if response.status_code == 200:
                    async for chunk in response.aiter_bytes():
                        body += chunk
                        if len(body) > limit:
                            raise Unavailable(tr("An answer was larger than OpsTend reads."))
                return response.status_code, bytes(body), response.headers
            finally:
                await response.aclose()
        raise Unavailable(tr("An answer was redirected too often."))

    async def json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        """A JSON answer, or None for 404. Other failures raise `Unavailable`."""
        accept = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        status, body, headers = await self._get(url, MAX_ANSWER, accept, params)
        if status == 404:
            return None
        if status in (403, 429) and (headers.get("x-ratelimit-remaining") == "0" or status == 429):
            raise Unavailable(
                tr(
                    "GitHub's limit for requests without a token is used up. Add a token to "
                    "the source, or look again later."
                )
                if not self.token
                else tr("GitHub's limit for requests is used up. Look again later."),
                _limit_end(headers),
            )
        if status == 401:
            raise Unavailable(tr("GitHub refused the token of this source."))
        if status != 200:
            raise Unavailable(
                tr("{host} answered {status}.", host=urlsplit(url).hostname or "", status=status)
            )
        try:
            return json.loads(body)
        except ValueError as exc:
            raise Unavailable(
                tr("{host} sent an unreadable answer.", host=urlsplit(url).hostname or "")
            ) from exc

    async def file(self, url: str) -> bytes | None:
        """A file of at most `MAX_FILE` bytes, or None when it does not exist."""
        status, body, _ = await self._get(url, MAX_FILE, {})
        if status == 404:
            return None
        if status != 200:
            raise Unavailable(
                tr("{host} answered {status}.", host=urlsplit(url).hostname or "", status=status)
            )
        return body


# -- verifying signatures --------------------------------------------------------------


Verify = Callable[[bytes, str], tuple[str, dict[str, Any]]]


@functools.cache
def keep_trust_root(data_dir: str | Path) -> None:
    """Keep Sigstore's trust root (its TUF metadata and cache, in the user's data and cache
    directories) under OpsTend's data directory, at the places a service user whose home is
    that directory has them anyway. A home that is closed (`ProtectHome=yes`) or belongs to
    another user of the same name made every signature check fail. Directories a person
    chose with `XDG_DATA_HOME` or `XDG_CACHE_HOME` stay."""
    base = Path(data_dir)
    os.environ.setdefault("XDG_DATA_HOME", str(base / ".local" / "share"))
    os.environ.setdefault("XDG_CACHE_HOME", str(base / ".cache"))


def _verifier() -> Any:
    from sigstore.verify import Verifier

    return Verifier.production()


def verify_bundle(bundle: bytes, repository: str) -> tuple[str, dict[str, Any]]:
    """Verify a Sigstore bundle with an in-toto statement: signed through GitHub Actions
    for `repository` (owner/name). Returns the signing workflow and the statement.
    Raises ImportError without the package `sigstore`, ValueError when it does not verify.
    """
    from cryptography.x509 import SubjectAlternativeName, UniformResourceIdentifier
    from sigstore.errors import VerificationError
    from sigstore.models import Bundle
    from sigstore.verify import policy

    wanted = policy.AllOf(
        [
            policy.OIDCIssuerV2(ISSUER),
            policy.OIDCSourceRepositoryURI(f"https://github.com/{repository}"),
        ]
    )
    try:
        parsed = Bundle.from_json(bundle)
        kind, payload = _verifier().verify_dsse(parsed, wanted)
    except VerificationError as exc:
        raise ValueError(str(exc)[:300]) from exc
    except Exception as exc:  # a malformed bundle raises many kinds of errors
        raise ValueError(type(exc).__name__) from exc
    if kind != IN_TOTO:
        raise ValueError("not an in-toto statement")
    names = parsed.signing_certificate.extensions.get_extension_for_class(SubjectAlternativeName)
    signer = next(iter(names.value.get_values_for_type(UniformResourceIdentifier)), "")
    statement = json.loads(payload)
    if not isinstance(statement, dict):
        raise ValueError("not an in-toto statement")
    return str(signer), statement


def _about(statement: dict[str, Any], digest: str) -> bool:
    """Whether a statement names exactly this digest as its subject."""
    want = digest.removeprefix("sha256:")
    subjects = statement.get("subject")
    return isinstance(subjects, list) and any(
        isinstance(s, dict)
        and isinstance(s.get("digest"), dict)
        and s["digest"].get("sha256") == want
        for s in subjects[:50]
    )


# -- looking ---------------------------------------------------------------------------


def github_path(url: str | None) -> str | None:
    """owner/name of a GitHub repository address, or None."""
    if not url:
        return None
    try:
        repository = Repository.parse(url)
    except ValueError:
        return None
    return repository.path if repository.host == "github.com" else None


def newest_release(listed: Any) -> dict[str, Any] | None:
    """The release with the highest version among GitHub's list: no drafts, and no
    pre-releases by the version string (`v1.2.0-rc.1`). GitHub's own pre-release flag does
    not count: the shared release action of grethel-labs sets it on every 0.x release."""
    best: tuple[tuple[int, ...], dict[str, Any]] | None = None
    for release in listed if isinstance(listed, list) else []:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        tag = release.get("tag_name")
        if not isinstance(tag, str) or not TAG.fullmatch(tag):
            continue
        parsed = parse_version(tag)
        if parsed is None or parsed[1]:
            continue
        if best is None or parsed[0] > best[0]:
            best = (parsed[0], release)
    return best[1] if best else None


class Finder:
    """Looks in the sources and keeps what it found."""

    def __init__(
        self,
        transport: httpx.AsyncBaseTransport | None = None,
        registry: Registry | None = None,
        verify: Verify | None = None,
    ) -> None:
        self.transport = transport
        self.registry = registry or Registry(transport)
        self.verify = verify or verify_bundle
        self.texts: dict[str, str] = {}  # key -> the adapter file as found
        self.earlier: dict[str, Earlier] = {}  # key -> the same file at the entry's version
        self._before: dict[str, str] = {}  # `texts` of the look before the last one
        self.lock = asyncio.Lock()

    async def look(
        self,
        sources: Sources,
        tokens: dict[str, str],
        shipped: dict[str, Adapter],
        earlier: Mapping[str, str] | None = None,
        entries: Collection[str] = (),
    ) -> Report:
        """Ask every enabled source. A source that cannot be asked is a gap, not silence.
        `earlier` (adapter id -> version) names approved catalog entries whose own release
        is fetched too, so that `builder.follow` can recognise them (`Finder.earlier`).
        `entries`: ids of approved and built-in catalog entries; the images of a newer
        version of one are pinned and checked even when it breaks a rule, because the
        version in use may break it already (`builder.follow.forgiven`)."""
        async with self.lock:
            report = Report(checked_at=utcnow())
            texts: dict[str, str] = {}
            olds: dict[str, Earlier] = {}
            images: dict[str, ImageCheck] = {}
            for source in sources.sources:
                if not source.enabled:
                    continue
                found: list[tuple[Found, str]] = []
                gaps: list[Gap] = []
                try:
                    async with (
                        asyncio.timeout(SOURCE_SECONDS),
                        httpx.AsyncClient(
                            timeout=TIMEOUT, follow_redirects=False, transport=self.transport
                        ) as client,
                    ):
                        web = Web(client, tokens.get(source.id, ""))
                        if source.kind == SourceKind.GITHUB:
                            await self._github(web, source, found, gaps)
                        elif source.kind == SourceKind.REGISTRY:
                            for image in source.images:
                                await self._image(web, source, image, found, gaps, quiet=False)
                        else:
                            await self._hub(web, source, found, gaps)
                        for item, text in found:
                            await self._check(web, item, text, shipped, images, entries)
                        if earlier and source.kind == SourceKind.GITHUB:
                            await self._earlier(web, source, found, earlier, olds)
                except TimeoutError:
                    gaps.append(
                        Gap(source=source.id, text=tr("Looking took too long."), unanswered=True)
                    )
                except Unavailable as exc:
                    gaps.append(
                        Gap(source=source.id, text=exc.text, unanswered=True, until=exc.until)
                    )
                except (httpx.HTTPError, RegistryError) as exc:
                    gaps.append(
                        Gap(
                            source=source.id,
                            text=tr(
                                "The source did not answer ({reason}).", reason=type(exc).__name__
                            ),
                            unanswered=True,
                        )
                    )
                for item, text in found:
                    if item.key not in texts and len(report.found) < MAX_FOUND:
                        item.seen_at = report.checked_at
                        texts[item.key] = text
                        report.found.append(item)
                report.gaps += gaps
            self._before = self.texts
            self.texts = texts
            self.earlier = olds
            return report

    async def _earlier(
        self,
        web: Web,
        source: CatalogSource,
        found: list[tuple[Found, str]],
        earlier: Mapping[str, str],
        olds: dict[str, Earlier],
    ) -> None:
        """For each found service whose id names an entry in `earlier` at another version,
        the same file of that repository's release `v<version>`."""
        for item, _ in found:
            version = earlier.get(item.adapter)
            path = github_path(item.repository)
            if version is None or version == item.version or path is None:
                continue
            try:
                release = await web.json(
                    f"{API}/repos/{path}/releases/tags/{quote('v' + version, safe='')}"
                )
                if (
                    not isinstance(release, dict)
                    or release.get("draft")
                    or release.get("tag_name") != f"v{version}"
                ):
                    continue
                at: list[tuple[Found, str]] = []
                await self._read(web, source, path, release, at, [])
            except Unavailable:
                continue
            for old, text in at:
                if old.file == item.file and old.adapter == item.adapter:
                    olds[item.key] = Earlier(
                        version=version,
                        release=str(old.release),
                        file=old.file,
                        sha256=old.sha256,
                        text=text,
                    )
                    break

    def text(self, key: str) -> str | None:
        return self.texts.get(key)

    def carry(self, report: Report, before: Report | None, sources: Sources) -> None:
        """Add to `report` what was found `before` where this look got no answer, with the
        time it was seen. An answer that offers nothing removes it; this does not."""
        asked = {x.id: x for x in sources.sources if x.enabled}
        have = {x.key for x in report.found}
        for gap in report.gaps:
            source = asked.get(gap.source)
            if not gap.unanswered or before is None or source is None:
                continue
            for item in before.found:
                where = item.asked or github_path(item.repository) or ""
                if (
                    item.source != gap.source
                    or item.key in have
                    or (gap.subject and where != gap.subject)
                    or (source.kind == SourceKind.REGISTRY and where not in source.images)
                    or len(report.found) >= MAX_FOUND
                ):
                    continue
                item = item.model_copy(update={"seen_at": item.seen_at or before.checked_at})
                have.add(item.key)
                report.found.append(item)
                if (text := self._before.get(item.key)) is not None:
                    self.texts[item.key] = text
                if item.seen_at and (gap.kept_since is None or item.seen_at < gap.kept_since):
                    gap.kept_since = item.seen_at
        report.gaps = [g for g in report.gaps if not g.quiet or g.kept_since]

    # -- GitHub ---------------------------------------------------------------------

    async def _github(
        self, web: Web, source: CatalogSource, found: list[tuple[Found, str]], gaps: list[Gap]
    ) -> None:
        answer = await web.json(
            f"{API}/search/repositories",
            params={
                "q": f"topic:{source.topic} user:{source.owner} archived:false",
                "per_page": MAX_REPOSITORIES,
                "sort": "updated",
            },
        )
        items = answer.get("items") if isinstance(answer, dict) else None
        if not isinstance(items, list):
            raise Unavailable(tr("GitHub sent an unreadable answer."))
        for item in items[:MAX_REPOSITORIES]:
            path = item.get("full_name") if isinstance(item, dict) else None
            if (
                not isinstance(path, str)
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", path)
                or ".." in path
                or path.split("/")[0].casefold() != source.owner.casefold()
                or item.get("private")
                or item.get("disabled")
            ):
                continue
            known = len(found)
            try:
                await self._release(web, source, path, found, gaps)
            except Unavailable as exc:
                gaps.append(
                    Gap(
                        source=source.id,
                        subject=path,
                        text=exc.text,
                        unanswered=True,
                        until=exc.until,
                    )
                )
            for one, _text in found[known:]:
                one.asked = path

    async def _release(
        self,
        web: Web,
        source: CatalogSource,
        path: str,
        found: list[tuple[Found, str]],
        gaps: list[Gap],
    ) -> None:
        listed = await web.json(f"{API}/repos/{path}/releases", params={"per_page": MAX_RELEASES})
        release = newest_release(listed)
        if release is None:
            gaps.append(Gap(source=source.id, subject=path, text=tr("It has no release yet.")))
            return
        await self._read(web, source, path, release, found, gaps)

    async def _read(
        self,
        web: Web,
        source: CatalogSource,
        path: str,
        release: dict[str, Any],
        found: list[tuple[Found, str]],
        gaps: list[Gap],
    ) -> None:
        """The adapters of one release: its assets, or the files at the tag's commit."""
        tag = str(release["tag_name"])
        commit_doc = await web.json(f"{API}/repos/{path}/commits/{quote(tag, safe='')}")
        commit = commit_doc.get("sha") if isinstance(commit_doc, dict) else None
        if not isinstance(commit, str) or not SHA.fullmatch(commit):
            raise Unavailable(tr("GitHub did not say which commit the release {tag} is.", tag=tag))
        url = f"https://github.com/{path}"
        before = len(found)
        prefix = f"https://github.com/{path}/releases/download/"
        assets = [
            a
            for a in release.get("assets") or []
            if isinstance(a, dict)
            and isinstance(a.get("name"), str)
            and ASSET.fullmatch(a["name"])
            and isinstance(a.get("browser_download_url"), str)
            and a["browser_download_url"].startswith(prefix)
        ][:MAX_FILES]
        for asset in assets:
            if int(asset.get("size") or 0) > MAX_FILE:
                gaps.append(
                    Gap(
                        source=source.id,
                        subject=f"{path} {asset['name']}",
                        text=tr("The adapter is too large."),
                    )
                )
                continue
            body = await web.file(asset["browser_download_url"])
            if body is None:
                continue
            said = str(asset.get("digest") or "")
            if said and said != "sha256:" + hashlib.sha256(body).hexdigest():
                gaps.append(
                    Gap(
                        source=source.id,
                        subject=f"{path} {asset['name']}",
                        text=tr("The file does not match the checksum GitHub gives for it."),
                    )
                )
                continue
            found.append(
                self._found(
                    source, body, url, tag, commit, asset["name"], asset["browser_download_url"]
                )
            )
        if not assets:
            listing = await web.json(
                f"{API}/repos/{path}/contents/{FOLDER}", params={"ref": commit}
            )
            files = [
                f
                for f in (listing if isinstance(listing, list) else [])
                if isinstance(f, dict)
                and f.get("type") == "file"
                and isinstance(f.get("path"), str)
                and ADAPTER_PATH.fullmatch(f["path"])
                and ".." not in f["path"].split("/")
            ][:MAX_FILES]
            for entry in files:
                if int(entry.get("size") or 0) > MAX_FILE:
                    continue
                body = await web.file(
                    f"https://raw.githubusercontent.com/{path}/{commit}/{quote(entry['path'])}"
                )
                if body is not None:
                    found.append(
                        self._found(
                            source, body, url, tag, commit, entry["path"],
                            f"https://github.com/{path}/blob/{commit}/{quote(entry['path'])}",
                        )
                    )  # fmt: skip
        if len(found) == before:
            gaps.append(
                Gap(
                    source=source.id,
                    subject=path,
                    text=tr("Its release {tag} has no adapter for OpsTend.", tag=tag),
                )
            )

    # -- container images ---------------------------------------------------------------

    async def _hub(
        self, web: Web, source: CatalogSource, found: list[tuple[Found, str]], gaps: list[Gap]
    ) -> None:
        answer = await web.json(
            f"{HUB}/v2/namespaces/{source.owner}/repositories",
            params={"page_size": MAX_HUB, "ordering": "last_updated"},
        )
        if answer is None:
            raise Unavailable(tr("Docker Hub has no namespace {name}.", name=source.owner))
        results = answer.get("results") if isinstance(answer, dict) else None
        if not isinstance(results, list):
            raise Unavailable(tr("Docker Hub sent an unreadable answer."))
        for item in results[:MAX_HUB]:
            name = item.get("name") if isinstance(item, dict) else None
            if (
                isinstance(name, str)
                and re.fullmatch(r"[a-z0-9]+(?:[._-][a-z0-9]+)*", name)
                and not item.get("is_private")
            ):
                # Docker Hub's own list of recent tags: the registry's list is in name
                # order and can be thousands long.
                listed = await web.json(
                    f"{HUB}/v2/namespaces/{source.owner}/repositories/{name}/tags",
                    params={"page_size": 25, "ordering": "last_updated"},
                )
                tags = [
                    str(t["name"])
                    for t in (listed or {}).get("results") or []
                    if isinstance(t, dict) and isinstance(t.get("name"), str)
                ]
                await self._image(
                    web, source, f"docker.io/{source.owner}/{name}", found, gaps, quiet=True,
                    tags=tags,
                )  # fmt: skip

    async def _image(
        self,
        web: Web,
        source: CatalogSource,
        image: str,
        found: list[tuple[Found, str]],
        gaps: list[Gap],
        quiet: bool,
        tags: list[str] | None = None,
    ) -> None:
        """The adapter an image points at with its labels, at the newest version tag."""

        def gap(text: str, unanswered: bool = False, until: datetime | None = None) -> None:
            if unanswered or not quiet:
                gaps.append(
                    Gap(
                        source=source.id,
                        subject=image,
                        text=text,
                        unanswered=unanswered,
                        until=until,
                        quiet=quiet,
                    )
                )

        try:
            versions = newest(tags if tags is not None else await self.registry.tags(image), 1)
            if not versions:
                return gap(tr("It has no version tag."))
            tag = versions[0]
            digest = await self.registry.digest(f"{image}:{tag}")
            labels = await self.registry.labels(f"{image}@{digest}")
        except RegistryError as exc:
            return gap(
                tr("The registry did not answer: {reason}", reason=i18n.said(exc, 200)), True
            )
        path = github_path(labels.get(SOURCE_LABEL))
        revision = (labels.get(REVISION) or "").lower()
        if path is None or not SHA.fullmatch(revision):
            return gap(
                tr("The image does not say which GitHub repository and commit it was built from.")
            )
        file = labels.get(ADAPTER_LABEL) or DEFAULT_PATH
        if not ADAPTER_PATH.fullmatch(file) or ".." in file.split("/"):
            return gap(
                tr("The image's label {label} is not a path to a YAML file.", label=ADAPTER_LABEL)
            )
        try:
            body = await web.file(
                f"https://raw.githubusercontent.com/{path}/{revision}/{quote(file)}"
            )
        except Unavailable as exc:
            return gap(exc.text, True, exc.until)
        if body is None:
            return gap(
                tr(
                    "There is no adapter at {path} in the commit the image was built from.",
                    path=file,
                )
            )
        item, text = self._found(
            source, body, f"https://github.com/{path}", tag, revision, file,
            f"https://github.com/{path}/blob/{revision}/{quote(file)}",
        )  # fmt: skip
        item.asked = image
        item.notes.append(Note(text=tr("Found through the image {image}.", image=f"{image}:{tag}")))
        found.append((item, text))

    # -- reading and checking a file ---------------------------------------------------

    def _found(
        self,
        source: CatalogSource,
        body: bytes,
        repository: str,
        release: str,
        commit: str,
        file: str,
        file_url: str,
    ) -> tuple[Found, str]:
        text = body.decode("utf-8", errors="replace")
        own = OWN_ID.search(text)
        adapter = own.group(1) if own else ""
        meta: dict[str, Any] = {}
        with contextlib.suppress(yaml.YAMLError):
            if not any(isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(text)):
                loaded = yaml.safe_load(text)
                meta = loaded if isinstance(loaded, dict) else {}
        item = Found(
            key=f"{source.id}/{adapter or file}@{hashlib.sha256(body).hexdigest()[:12]}",
            source=source.id,
            kind=source.kind,
            adapter=adapter,
            name=str(meta.get("name") or adapter or file)[:120],
            version=str(meta.get("version") or "")[:40],
            description=str(meta.get("description") or "")[:400],
            category=str(meta.get("category") or "other")[:40],
            repository=repository,
            release=release,
            commit=commit,
            file=file,
            file_url=file_url,
            sha256=hashlib.sha256(body).hexdigest(),
        )
        return item, text

    async def _check(
        self,
        web: Web,
        item: Found,
        text: str,
        shipped: dict[str, Adapter],
        images: dict[str, ImageCheck],
        entries: Collection[str] = (),
    ) -> None:
        """Read the file as an adapter, pin its images and check their signatures. One
        with problems is pinned only when it is a version of a catalog entry (`entries`)."""
        problems = [str(p) for p in readable(item, text)]
        adapter = None
        if not problems:
            checked = draft.check(
                text, text, set(), item.adapter, item.repository, by_person=True, published=True
            )
            problems = [str(p) for p in checked.problems]
            adapter = checked.adapter
        if adapter is not None:
            item.name, item.version, item.description = (
                adapter.name,
                adapter.version,
                adapter.description,
            )
            item.category, item.provides = adapter.category, [str(p) for p in adapter.provides]
            homepage = adapter.homepage or ""
            item.homepage = homepage if homepage.startswith("https://") else None
            if adapter.build is not None or any(not s.image for s in adapter.services):
                problems.append(
                    tr(
                        "It builds images from source. Found services must name published "
                        "images; add it under Add any software instead."
                    )
                )
        item.problems = [Note(text=p) for p in problems]
        if (builtin := shipped.get(item.adapter)) is not None:
            item.builtin_version = builtin.version
            mine, theirs = parse_version(item.version), parse_version(builtin.version)
            item.newer = bool(mine and theirs and mine[0] > theirs[0])
        if adapter is None or (problems and item.adapter not in entries):
            return
        if adapter.build is not None or any(not s.image for s in adapter.services):
            return
        for service in adapter.services:
            assert service.image is not None  # noqa: S101 - checked above
            if service.image not in images:
                images[service.image] = await self._image_check(web, service.image)
            check = images[service.image].model_copy(update={"service": service.name})
            item.images.append(check)
            if check.source and item.repository and check.source != github_path(item.repository):
                item.notes.append(
                    Note(
                        text=tr(
                            "{image} was built from {source}, not from this repository.",
                            image=service.image,
                            source=check.source,
                        )
                    )
                )
            if not check.pinned:
                item.problems.append(Note(text=check.detail))

    async def _image_check(self, web: Web, image: str) -> ImageCheck:
        registry, repository, suffix = image_parts(image)
        tag, digest = tag_and_digest(suffix)
        name = f"{registry}/{repository}"
        out = ImageCheck(service="", image=image)
        try:
            if not digest:
                digest = await self.registry.digest(image)
            labels = await self.registry.labels(f"{name}@{digest}")
        except RegistryError as exc:
            out.detail = tr(
                "{image} could not be found in its registry: {reason}",
                image=image,
                reason=i18n.said(exc, 200),
            )
            return out
        out.pinned = f"{name}{':' + tag if tag else ''}@{digest}"
        out.source = github_path(labels.get(SOURCE_LABEL))
        if out.source is None:
            out.detail = tr("The image names no GitHub repository, so no signature was looked for.")
            return out
        try:
            answer = await web.json(
                f"{API}/repos/{out.source}/attestations/{digest}",
                params={"per_page": MAX_ATTESTATIONS},
            )
        except Unavailable as exc:
            out.detail = exc.text
            return out
        records = answer.get("attestations") if isinstance(answer, dict) else None
        if not records:
            out.signature = "unsigned"
            out.detail = tr("The project published no signed build record for this image.")
            return out
        failed = ""
        for record in records[:MAX_ATTESTATIONS]:
            bundle = record.get("bundle") if isinstance(record, dict) else None
            if not isinstance(bundle, dict):
                continue
            try:
                signer, statement = await asyncio.to_thread(
                    self.verify, json.dumps(bundle).encode(), out.source
                )
            except ImportError:
                out.detail = tr(
                    "Signatures cannot be checked here: the package sigstore is not installed."
                )
                return out
            except ValueError as exc:
                failed = str(exc)[:200]
                continue
            except Exception as exc:  # e.g. Sigstore's trust root could not be fetched
                out.detail = tr(
                    "The signature could not be checked: {reason}", reason=type(exc).__name__
                )
                return out
            if _about(statement, digest):
                out.signature, out.signer = "verified", signer
                out.detail = tr("Signed build record verified: built by {signer}.", signer=signer)
                return out
            failed = failed or "the record is about another image"
        out.signature = "failed"
        out.detail = tr("The signed build record does not verify: {reason}", reason=failed or "-")
        return out


def readable(item: Found, text: str) -> list[str]:
    """Problems before the adapter rules are even asked."""
    if not item.adapter:
        return [tr("The file has no adapter id.")]
    if "\x00" in text:
        return [tr("This is not valid YAML: {error}", error="NUL")]
    return []


def taken_id(item: Found, shipped: Iterable[str]) -> str:
    """The id a found adapter gets in the catalog: its own, or, when OpsTend ships one
    with that id, its own with the version, so that the built-in one stays as it is."""
    if item.adapter not in set(shipped):
        return item.adapter
    slug = re.sub(r"[^a-z0-9]+", "-", f"{item.adapter}-{item.version}".lower()).strip("-")
    return slug[:40].rstrip("-")


class Refused(ValueError):
    """A found service that cannot become a catalog entry; the text says why."""


def adapter_from(item: Found, text: str, adapter_id: str, known: Collection[str] = ()) -> Adapter:
    """The catalog entry a found service becomes under `adapter_id`: read again with the
    rules for every adapter, its images pinned to the digests checked when it was found,
    and notes that say where it came from and what its signatures said. `known`: problems
    the version in use has in the same words already (`builder.follow.known_problems`);
    they do not stop a newer version of it."""
    problems = [p.text for p in item.problems if p.text not in known]
    if problems:
        raise Refused(tr("This service cannot be added: {problem}", problem=problems[0]))
    checked = draft.check(
        text, text, set(), adapter_id, item.repository, by_person=True, published=True
    )
    left = [str(p) for p in checked.problems if str(p) not in known]
    if left or checked.adapter is None:
        raise Refused(
            tr("This service cannot be added: {problem}", problem=left[0] if left else "-")
        )
    adapter = checked.adapter
    pins = {c.service: c.pinned for c in item.images}
    for service in adapter.services:
        pinned = pins.get(service.name)
        if not pinned:
            raise Refused(tr("An image of this service could not be pinned. Look again."))
        service.image = pinned
    adapter.notes = [
        *adapter.notes,
        tr(
            "Taken from {file} of {repository} at {release} (SHA-256 {sha256}).",
            file=item.file,
            repository=item.repository or item.source,
            release=item.release or "-",
            sha256=item.sha256[:16],
        ),
        *(tr("{service}: {result}", service=c.service, result=c.detail) for c in item.images),
    ]
    return adapter


async def tokens(
    sources: Sources, reveal: Callable[[str], str]
) -> tuple[dict[str, str], list[Gap]]:
    """The GitHub tokens of the enabled sources. One that cannot be read is a gap: the
    source is then asked without it."""
    out: dict[str, str] = {}
    gaps: list[Gap] = []
    for source in sources.sources:
        if not (source.enabled and source.secret_id):
            continue
        try:
            out[source.id] = str(await asyncio.to_thread(reveal, source.secret_id))
        except Exception:  # unreadable for any reason: ask without it, and say so
            gaps.append(
                Gap(
                    source=source.id,
                    text=tr("The token of this source cannot be read now; asked without it."),
                )
            )
    return out, gaps


def kept(store: Any) -> Report | None:
    """What the last look found, as every node keeps it."""
    raw = store.meta(REPORT)
    if not raw:
        return None
    try:
        return Report.model_validate_json(raw)
    except ValueError:
        return None


async def look_and_keep(rt: Runtime) -> Report:
    """Look in every enabled source now and keep the result in the replicated store."""
    sources = load(rt.store)
    secrets, gaps = await tokens(sources, rt.vault.reveal)
    from opstend.builder import follow  # it reads this module's models

    earlier = follow.unrecognised(rt.store, rt.adapters())
    entries = {
        a.id
        for a in rt.adapters().values()
        if a.status in (AdapterStatus.APPROVED, AdapterStatus.CURATED)
    }
    report = await rt.published.look(sources, secrets, rt.catalog, earlier, entries)
    report.gaps = gaps + report.gaps
    await follow.follow_all(rt, report, sources)
    # After following: what is only carried over keeps the state it had.
    rt.published.carry(report, kept(rt.store), sources)
    await rt.write({"op": "meta", "key": REPORT, "value": report.model_dump_json()})
    return report


class LookSettings(BaseModel):
    """How often OpsTend looks by itself, in the sources and for newer versions of the
    applications: every `interval_hours` (1 to 24), or only when asked (`null`)."""

    model_config = ConfigDict(extra="forbid")

    interval_hours: int | None = Field(
        default=DEFAULT_HOURS,
        ge=1,
        le=24,
        description="hours between two looks (1 to 24); null: only when a person asks",
    )


def look_settings(store: Any) -> LookSettings:
    raw = store.meta(LOOK)
    if not raw:
        return LookSettings()
    try:
        return LookSettings.model_validate_json(raw)
    except ValueError:
        log.warning("the stored look schedule is unreadable; using the default")
        return LookSettings()


def next_check(checked_at: datetime | None, hours: int | None) -> datetime | None:
    """When the leader looks next by itself: never with no schedule, now when it never
    looked."""
    if hours is None:
        return None
    if checked_at is None:
        return utcnow()
    return checked_at + timedelta(hours=hours)


async def look_when_due(rt: Runtime) -> None:
    """The leader looks by itself as the schedule says, while a source is enabled."""
    if not any(s.enabled for s in load(rt.store).sources):
        return
    last = kept(rt.store)
    due = next_check(last.checked_at if last else None, look_settings(rt.store).interval_hours)
    if due is None or utcnow() < due:
        return
    try:
        await look_and_keep(rt)
    except Exception:
        log.warning("looking for new services failed", exc_info=True)


__all__ = [
    "DEFAULT_HOURS",
    "HOSTS",
    "LOOK",
    "META",
    "REPORT",
    "CatalogSource",
    "Earlier",
    "Finder",
    "Follow",
    "Found",
    "Gap",
    "ImageCheck",
    "LookSettings",
    "Refused",
    "Report",
    "SourceKind",
    "Sources",
    "adapter_from",
    "default_sources",
    "keep_trust_root",
    "kept",
    "load",
    "look_and_keep",
    "look_settings",
    "look_when_due",
    "next_check",
    "taken_id",
    "tokens",
    "verify_bundle",
]
