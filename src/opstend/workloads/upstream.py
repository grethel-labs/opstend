"""Release notes and security advisories of applications, read where their software is
published.

* **Source.** Where an image comes from is read from its registry: the label or
  annotation `org.opencontainers.image.source` of the image that runs. Without one, the
  adapter's `origin` or `homepage` when it names a supported public repository and the adapter has
  one service, or the image is named like the repository.
* **Release notes.** From GitHub, GitLab.com or Codeberg release APIs. For GitHub, up to 100 releases;
  when the API's limit for this address is used up, the Atom feed of its releases, which
  lists the newest ten. A release belongs to an offered version when its tag names a
  version after the running one and up to the offered one (`between`). Drafts and
  pre-releases are left out.
* **Advisories.** The published security advisories of the repository on GitHub and
  OSV's entries for the repository at the tag of the running version, both asked of
  the vulnerability data service (opstend.vulndata), which asks GitHub and OSV and
  keeps the answers: it is OpsTend's one source of vulnerability data. Without it the
  advisories say since when and why they are unavailable, and the findings known
  before stay. Matched only to an exact running version: the label
  `org.opencontainers.image.version`, or a tag with three numbers.
* **Untrusted text.** What is fetched is written by others. It is kept as plain text (the
  HTML of the Atom feed is turned into text), cut to `MAX_BODY` characters per release
  and `MAX_RELEASES` releases per offered version, never rendered as HTML, and never
  given to a model.
* **Marks.** Lines that mention breaking changes, migrations or security are marked by
  the fixed keyword rules in `RULES`, not by a model.

The leader fetches all of it when it looks for new versions (`Runtime.check_app_updates`),
with time-outs and size limits, and keeps the answers for six hours in a file in its data
directory (`Cache`), using ETags for the GitHub release API. What each application
needs is stored as `KIND`, so that every node shows it.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import json
import logging
import os
import re
import time
from collections.abc import Callable, Sequence
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx
from pydantic import Field

from opstend.core.models import Finding, FindingKind, Severity, Stored, utcnow
from opstend.i18n import tr
from opstend.security import advisories as vulnerability_service
from opstend.security.scanner import AGENT, osv_severity, update_advice
from opstend.workloads.models import Workload
from opstend.workloads.registry import REVISION, Registry, RegistryError, image_parts, parse_version
from opstend.workloads.updates import AppUpdates, UpdateKind, pinned, reference

log = logging.getLogger("opstend.updates")

KIND = "app_notes"
API = "https://api.github.com"
GITHUB = "https://github.com"
TIMEOUT = 15.0
MAX_ANSWER = 4 * 1024 * 1024  # bytes of one answer
MAX_BODY = 20_000  # characters kept of one release's notes
MAX_RELEASES = 8  # releases kept per offered version
FULL_LIST = 10  # the shortest list of releases that may leave out older ones (Atom's)
MAX_ADVISORIES = 20
MAX_SUMMARY = 300
FRESH = 6 * 3600.0  # seconds an answer is used without asking again
# Unless it lacks a version that is offered: that one may be released a moment after the
# list was read. Then it is asked again, but not sooner than this.
SETTLED = 300.0
SOURCE = "org.opencontainers.image.source"
VERSION = "org.opencontainers.image.version"

# Set by tests: GitHub is then asked here.
transport: httpx.AsyncBaseTransport | None = None


class UpstreamError(RuntimeError):
    """Something could not be fetched. `code` names the reason (see `explain`)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code, self.detail = code, detail


# -- what is stored ----------------------------------------------------------------------


class Release(Stored):
    tag: str
    name: str = ""
    published: str = ""
    url: str
    body: str = ""
    cut: bool = False  # longer at the source


class Advisory(Stored):
    id: str  # GHSA-… or OSV's id
    cve: str | None = None
    summary: str = ""
    severity: str = "medium"
    url: str = ""
    fixed: str | None = None  # the first version that fixes it, if known


class Problem(Stored):
    code: str  # see explain()
    detail: str = ""  # technical, not translated
    subject: str = ""  # what it is about, such as the software's name


class Offered(Stored):
    """Release notes for one offered version."""

    service: str
    candidate: str
    releases: list[Release] = Field(default_factory=list)
    more: int = 0  # releases in between that are not kept
    gap: bool = False  # the list may leave out older releases in between, uncounted
    fixes: list[str] = Field(default_factory=list)  # advisories the version fixes


class Source(Stored):
    """Where one service's image comes from, and what is known about its version."""

    service: str
    repository: str = ""  # canonical repository path
    url: str = ""  # canonical repository URL, or unsupported source as named
    origin: str = ""  # label | adapter
    version: str = ""  # the exact running version, when known
    via: str = ""  # api | atom | changelog: where the notes came from
    notes: Problem | None = None  # why there are no release notes
    advisories: list[Advisory] = Field(default_factory=list)
    advisories_checked: bool = False
    advisory_problem: Problem | None = None


class AppNotes(Stored):
    """Release notes and advisories of one application. The id is the application's."""

    id: str
    # When what follows was last found to differ (a look that finds the same writes nothing).
    checked_at: datetime = Field(default_factory=utcnow)
    sources: list[Source] = Field(default_factory=list)
    offered: list[Offered] = Field(default_factory=list)
    # Why the last look did not complete; what was read before stays.
    problem: Problem | None = None

    def notes_for(self, service: str, candidate: str) -> Offered | None:
        """The notes of an offered version: by its exact image, else by its version (a tag
        that moved to another digest has the same release notes)."""
        exact = next(
            (o for o in self.offered if o.service == service and o.candidate == candidate), None
        )
        version = reference(candidate)[1]
        return exact or next(
            (o for o in self.offered
             if o.service == service and version and reference(o.candidate)[1] == version),
            None,
        )  # fmt: skip

    def source_of(self, service: str) -> Source | None:
        return next((s for s in self.sources if s.service == service), None)


def explain(problem: Problem) -> str:
    """Why release notes or advisories are missing, in the reader's language."""
    texts = {
        "no_source": tr(
            "No source repository is known for this image, so its release notes cannot be shown."
        ),
        "not_github": tr(
            "The release notes source {url} is not supported.",
            url=problem.detail,
        ),
        "unreachable": tr(
            "The release notes could not be fetched: {reason}.", reason=problem.detail
        ),
        "not_found": tr("GitHub has no repository {repository}.", repository=problem.detail),
        "packaging": tr(
            "The image's source label names its packaging repository {repository}, not the "
            "source of {name}.",
            repository=problem.detail,
            name=problem.subject,
        ),
        "not_read": tr(
            "The release notes of this version are read the next time OpsTend looks for new "
            "versions."
        ),
        "no_releases": tr(
            "{repository} has no releases for these versions.", repository=problem.detail
        ),
        "version_unknown": tr(
            "The running version {version} is not exact, so security advisories cannot be "
            "matched to it.",
            version=problem.detail,
        ),
        "advisories_unreachable": tr(
            "Security advisories could not be fetched: {reason}.", reason=problem.detail
        ),
        # The detail is since when (vulndata.gap); the slot's page says why.
        "vulnerability_data_unavailable": tr(
            "Vulnerability data unavailable since {since}: security advisories are not known. "
            "Applications, System services, Vulnerability data says why.",
            since=problem.detail.replace("T", " ")[:16] + " UTC",
        ),
    }
    return texts.get(problem.code, problem.detail or problem.code)


# -- where an image comes from -----------------------------------------------------------

_REPO = re.compile(r"[A-Za-z0-9_.-]{1,100}")


def github_repository(url: str) -> str | None:
    """'owner/name' of a GitHub address (https://github.com/owner/name[.git][/…])."""
    url = url.strip().removeprefix("git+")
    try:
        parts = urlsplit(url if "://" in url else f"https://{url}")
    except ValueError:
        return None
    if parts.scheme not in ("https", "http") or (parts.hostname or "") not in (
        "github.com",
        "www.github.com",
    ):
        return None
    path = [p for p in parts.path.split("/") if p]
    if len(path) < 2:
        return None
    owner, name = path[0], path[1].removesuffix(".git")
    if not all(_REPO.fullmatch(p) and p not in (".", "..") for p in (owner, name)):
        return None
    return f"{owner}/{name}"


def release_repository(url: str) -> tuple[str, str] | None:
    """Canonical host and path. Network requests only go to supported public forges."""
    github = github_repository(url)
    if github:
        return "github.com", github
    try:
        parts = urlsplit(url.strip().removeprefix("git+"))
        host = parts.hostname
        if parts.scheme != "https" or parts.username or parts.port is not None:
            return None
    except ValueError:
        return None
    if host not in ("gitlab.com", "codeberg.org"):
        return None
    path = parts.path.strip("/").split("/-/", 1)[0].split("/")
    if host == "codeberg.org":
        path = path[:2]
    path[-1] = path[-1].removesuffix(".git")
    if len(path) < 2 or not all(_REPO.fullmatch(p) and p not in (".", "..") for p in path):
        return None
    return host, "/".join(path)


# Repositories that build images of software made elsewhere: their releases are not the
# software's. Docker's official images (docker.io/library/…) all name such a repository.
PACKAGING_OWNERS = ("docker-library",)
PACKAGING_REPOSITORIES = ("bitnami/containers",)
PACKAGING_PREFIXES = ("linuxserver/docker-",)


def packaging(image: str, repo: str) -> bool:
    """Whether `repo`, named by the image's source label, only packages the software."""
    registry, repository, _ = image_parts(image)
    return (
        repo.split("/")[0] in PACKAGING_OWNERS
        or repo in PACKAGING_REPOSITORIES
        or repo.startswith(PACKAGING_PREFIXES)
        or (registry == "docker.io" and repository.startswith("library/"))
    )


def from_adapter(image: str, adapter: Any, services: int) -> tuple[str, str] | None:
    """The adapter's repository, for an image that is clearly its software: the adapter
    has one service, or the image is named like the repository (a database beside it is
    not)."""
    if adapter is None:
        return None
    for url in (getattr(adapter, "origin", None), getattr(adapter, "homepage", None)):
        upstream = release_repository(url or "")
        if upstream is None:
            continue
        name = reference(image)[0].rsplit("/", 1)[-1].lower()
        if services == 1 or name == upstream[1].rsplit("/", 1)[-1].lower():
            return upstream
    return None


# -- versions ----------------------------------------------------------------------------

# v1.2.3, 1.2, release-1.2.3, server-v1.2.3, app@1.2.3; never a pre-release (1.2.3-rc1).
_RELEASE_TAG = re.compile(r"(?:[A-Za-z][\w.-]*?[-_/@])?v?(\d{1,6}(?:\.\d{1,6}){0,3})")


def tag_version(tag: str) -> tuple[int, ...] | None:
    """The version a release tag names, None for anything else."""
    match = _RELEASE_TAG.fullmatch(tag.strip()[:100])
    return tuple(int(p) for p in match.group(1).split(".")) if match else None


def image_version(tag: str) -> tuple[int, ...] | None:
    """The version an image tag names, without its variant (2.3-alpine is 2.3)."""
    parsed = parse_version(tag)
    if parsed is None or parsed[0][0] >= 10000:  # dates are not versions
        return None
    return parsed[0]


def between(
    current: tuple[int, ...], offered: tuple[int, ...], releases: list[Release]
) -> tuple[list[Release], int]:
    """The releases after `current` and up to `offered`, newest first, and how many more
    there are than `MAX_RELEASES`. A version is compared as far as the image tag names it:
    after tag `1` comes 2.0.0, up to tag `2` goes 2.9.1.

    With too many, the newest ones are kept and the first one after `current` (which
    usually says what changes most), and the rest are counted.
    """
    seen: dict[tuple[int, ...], Release] = {}
    for r in releases:
        version = tag_version(r.tag)
        if version is None:
            continue
        if version[: len(current)] > current and version[: len(offered)] <= offered:
            # One release per version: a plain tag (v1.2.3) before one with a prefix.
            known = seen.get(version)
            if known is None or (_plain(r.tag) and not _plain(known.tag)):
                seen[version] = r
    ordered = [seen[v] for v in sorted(seen, reverse=True)]
    if len(ordered) <= MAX_RELEASES:
        return ordered, 0
    return [*ordered[: MAX_RELEASES - 1], ordered[-1]], len(ordered) - MAX_RELEASES


def reaches_not(current: tuple[int, ...], releases: list[Release]) -> bool:
    """Whether the list may lack releases after `current`: it is as long as a list that
    leaves out older ones, and nothing in it is as old as the running version."""
    versions = [v for r in releases if (v := tag_version(r.tag)) is not None]
    return (
        len(releases) >= FULL_LIST
        and bool(versions)
        and all(v[: len(current)] > current for v in versions)
    )


def _plain(tag: str) -> bool:
    return re.fullmatch(r"v?[\d.]+", tag) is not None


def _padded(v: tuple[int, ...]) -> tuple[int, ...]:
    return (*v, 0, 0, 0, 0)[:4]


def exact_version(tag: str, labels: dict[str, str]) -> str:
    """The exact version that runs: the image's version label if it agrees with the tag,
    else the tag if it names three numbers; empty when neither does."""
    named = image_version(tag)
    label = labels.get(VERSION, "")
    found = tag_version(label) if label else None
    if found is not None and len(found) >= 3 and (named is None or found[: len(named)] == named):
        return ".".join(map(str, found))
    if named is not None and len(named) >= 3:
        return ".".join(map(str, named))
    return ""


_CONSTRAINT = re.compile(r"(<=|>=|<|>|==|=)?\s?v?(\d{1,6}(?:\.\d{1,6}){0,3})(?:[-+][\w.]{0,40})?")


def affected(version: tuple[int, ...], ranges: str) -> bool | None:
    """Whether `version` is within a range such as '>= 1.0.0, < 1.23.9'. None when the
    range cannot be read."""
    if not ranges.strip():
        return None
    for part in ranges.split(","):
        match = _CONSTRAINT.fullmatch(part.strip()[:80])
        if match is None:
            return None
        op, bound = match.group(1) or "=", _padded(tuple(int(p) for p in match.group(2).split(".")))
        here = _padded(version)
        ok = {
            "<": here < bound,
            "<=": here <= bound,
            ">": here > bound,
            ">=": here >= bound,
            "=": here == bound,
            "==": here == bound,
        }[op]
        if not ok:
            return False
    return True


def first_fix(patched: str, running: tuple[int, ...]) -> str | None:
    """The lowest of the patched versions that is newer than the running one."""
    found: list[tuple[int, ...]] = []
    for part in re.split(r"[,\s]+", patched or ""):
        version = tag_version(part.lstrip(">=").strip())
        if version is not None and _padded(version) > _padded(running):
            found.append(version)
    return ".".join(map(str, sorted(found, key=_padded)[0])) if found else None


def fixes(candidate: tuple[int, ...], fixed: str | None) -> bool:
    """Whether an offered version (as far as its tag names it) includes a fix."""
    version = tag_version(fixed or "")
    if version is None:
        return False
    return _padded(candidate[: len(version)]) >= _padded(version[: len(candidate)])


# -- marking lines -----------------------------------------------------------------------

# Fixed keyword rules, matched without regard to case. A line can carry several marks.
RULES: dict[str, re.Pattern[str]] = {
    "breaking": re.compile(
        r"\bbreaking\b|\bbackwards?[- ]incompatib|\bincompatible\b|\bno longer supported\b"
        r"|\bremoved support\b|\bdrop(?:ped|s)? support\b|\baction required\b",
        re.I,
    ),
    "migration": re.compile(
        r"\bmigrat(?:e|es|ed|ion|ions|ing)\b|\bupgrade (?:guide|notes|steps|instructions)\b"
        r"|\bschema change|\bmanual (?:step|steps|action|intervention)\b|\bbefore upgrading\b",
        re.I,
    ),
    "security": re.compile(
        r"\bsecurity\b|\bCVE-\d{4}-\d{4,}\b|\bGHSA-\w{4}-\w{4}-\w{4}\b|\bvulnerab"
        r"|\bXSS\b|\bCSRF\b|\bSSRF\b|\bRCE\b|\binjection\b|\bexploit",
        re.I,
    ),
}


def marks(line: str) -> list[str]:
    """Which of `RULES` a line of release notes mentions."""
    return [name for name, rule in RULES.items() if rule.search(line)]


def marked_lines(body: str) -> list[dict[str, Any]]:
    """The lines of a release's notes, each with its marks."""
    return [{"text": line, "marks": marks(line)} for line in body.splitlines()]


# -- turning fetched text into plain text ------------------------------------------------


class _Text(HTMLParser):
    BLOCKS = frozenset(
        {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "pre",
         "tr", "table", "blockquote", "hr", "details", "summary"}
    )  # fmt: skip
    SKIP = frozenset({"script", "style", "template"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.out.append("\n")
            if tag == "li":
                self.out.append("- ")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCKS:
            self.out.append("\n")

    def handle_data(self, data: str) -> None:
        if not self.skipping:
            self.out.append(data)


def plain_text(markup: str) -> str:
    """The text of HTML, without any of its tags."""
    parser = _Text()
    parser.feed(markup)
    parser.close()
    return _tidy("".join(parser.out))


def _tidy(text: str) -> str:
    """Text without HTML comments, trailing blanks and runs of empty lines."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    kept, at = [], 0
    while (start := text.find("<!--", at)) >= 0:
        kept.append(text[at:start])
        end = text.find("-->", start + 4)
        at = len(text) if end < 0 else end + 3
    kept.append(text[at:])
    lines: list[str] = []
    for line in "".join(kept).split("\n"):
        line = line.rstrip()
        if line or (lines and lines[-1]):
            lines.append(line)
    return "\n".join(lines).strip()


def _cut(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit].rsplit("\n", 1)[0].rstrip(), True


def _release(repo: str, tag: str, name: str, published: str, body: str) -> Release:
    url = f"{GITHUB}/{repo}/releases/tag/{quote(tag, safe='')}"
    return _release_at(url, tag, name, published, body)


def _release_at(url: str, tag: str, name: str, published: str, body: str) -> Release:
    text, cut = _cut(_tidy(body), MAX_BODY)
    return Release(
        tag=tag[:100],
        name=re.sub(r"\s+", " ", name).strip()[:200],
        published=published[:40],
        url=url,
        body=text,
        cut=cut,
    )


def parse_api(repo: str, releases: Any) -> list[Release]:
    """Releases from GitHub's API, without drafts and pre-releases. A plain 0.x version
    counts although GitHub's flag says pre-release: release workflows set it for all of
    them (`builder.published` reads them the same way)."""
    out = []
    for r in releases if isinstance(releases, list) else []:
        if not isinstance(r, dict) or r.get("draft"):
            continue
        tag = str(r.get("tag_name") or "")
        version = tag_version(tag)
        if r.get("prerelease") and not (version and version[0] == 0 and _plain(tag)):
            continue
        if not tag:
            continue
        out.append(
            _release(repo, tag, str(r.get("name") or ""), str(r.get("published_at") or ""),
                     str(r.get("body") or ""))
        )  # fmt: skip
    return out


def _parts(text: str, opening: str, closing: str) -> list[tuple[str, str]]:
    """(attributes, inner text) of every element `opening…>…closing` in order."""
    out, at = [], 0
    while (start := text.find(opening, at)) >= 0:
        head = text.find(">", start)
        end = text.find(closing, head + 1) if head >= 0 else -1
        if end < 0:
            break
        out.append((text[start + len(opening) : head], text[head + 1 : end]))
        at = end + len(closing)
    return out


def _tags(text: str, opening: str) -> list[str]:
    """The attributes of every tag `opening…>`, such as `<link href="…"/>`."""
    out, at = [], 0
    while (start := text.find(opening, at)) >= 0:
        head = text.find(">", start)
        if head < 0:
            break
        out.append(text[start + len(opening) : head])
        at = head + 1
    return out


def _first(text: str, opening: str, closing: str) -> tuple[str, str] | None:
    found = _parts(text, opening, closing)
    return found[0] if found else None


def parse_atom(repo: str, feed: str) -> list[Release]:
    """Releases from the Atom feed of a repository's releases (the newest ten). The feed
    does not say which are pre-releases; those whose tag is not a version are left out
    by the matching anyway."""
    out = []
    for _, entry in _parts(feed, "<entry", "</entry>"):
        link = next((a for a in _tags(entry, "<link") if "/releases/tag/" in a), None)
        href = re.search(r'href="([^"]{1,500})"', link or "")
        if href is None or "/releases/tag/" not in href.group(1):
            continue
        tag = unquote(html.unescape(href.group(1)).rpartition("/releases/tag/")[2])
        title = _first(entry, "<title", "</title>")
        updated = _first(entry, "<updated", "</updated>")
        content = _first(entry, "<content", "</content>")
        out.append(
            _release(
                repo,
                tag,
                html.unescape(title[1]) if title else "",
                updated[1].strip() if updated else "",
                plain_text(html.unescape(content[1])) if content else "",
            )
        )
    return out


def parse_github_advisories(advisories: Any, running: tuple[int, ...]) -> list[Advisory]:
    """The published, not withdrawn advisories of a repository that `running` is in."""
    out = []
    for a in advisories if isinstance(advisories, list) else []:
        if (
            not isinstance(a, dict)
            or a.get("withdrawn_at")
            or a.get("state")
            not in (
                None,
                "published",
            )
        ):
            continue
        hit, fixed = False, None
        for v in a.get("vulnerabilities") or []:
            if not isinstance(v, dict) or not affected(
                running, str(v.get("vulnerable_version_range") or "")
            ):
                continue
            hit = True
            fixed = fixed or first_fix(str(v.get("patched_versions") or ""), running)
        ghsa = str(a.get("ghsa_id") or "")
        if hit and re.fullmatch(r"GHSA(-[23456789cfghjmpqrvwx]{4}){3}", ghsa):
            out.append(
                Advisory(
                    id=ghsa,
                    cve=_cve(a.get("cve_id")),
                    summary=str(a.get("summary") or "")[:MAX_SUMMARY],
                    severity=_severity(a.get("severity")),
                    url=f"{GITHUB}/advisories/{ghsa}",
                    fixed=fixed,
                )
            )
    return out


def parse_osv(answer: Any, running: tuple[int, ...]) -> list[Advisory]:
    """OSV's entries for a repository at a tag (OSV has already matched the version)."""
    out = []
    vulns = answer.get("vulns") if isinstance(answer, dict) else None
    for v in vulns if isinstance(vulns, list) else []:
        if not isinstance(v, dict) or v.get("withdrawn"):
            continue
        vid = str(v.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", vid):
            continue
        fixed = []
        for a in v.get("affected") or []:
            for r in (a or {}).get("ranges") or []:
                if (r or {}).get("type") in ("SEMVER", "ECOSYSTEM"):
                    fixed += [str(e["fixed"]) for e in r.get("events") or [] if "fixed" in e]
        aliases = [str(x) for x in v.get("aliases") or []]
        out.append(
            Advisory(
                id=vid,
                cve=next((_cve(x) for x in [vid, *aliases] if _cve(x)), None),
                summary=str(v.get("summary") or v.get("details") or "")[:MAX_SUMMARY],
                severity=osv_severity(v).value,
                url=f"https://osv.dev/vulnerability/{vid}",
                fixed=first_fix(",".join(fixed), running),
            )
        )
    return out


def _cve(value: Any) -> str | None:
    text = str(value or "")
    return text if re.fullmatch(r"CVE-\d{4}-\d{4,}", text) else None


def _severity(value: Any) -> str:
    text = str(value or "").lower()
    return text if text in ("low", "medium", "high", "critical") else "medium"


def merged(*sources: list[Advisory]) -> list[Advisory]:
    """One advisory per flaw: an OSV entry for a GHSA or CVE already listed is the same."""
    out: list[Advisory] = []
    known: set[str] = set()
    for found in sources:
        for a in found:
            names = {a.id, *([a.cve] if a.cve else [])}
            if names & known:
                continue
            known |= names
            out.append(a)
    return out[:MAX_ADVISORIES]


# -- what is kept between looks ----------------------------------------------------------


class Cache:
    """Answers of GitHub and OSV by what was asked, on the leader's disk (not replicated:
    everything in it can be fetched again). At most `MAX_ENTRIES`; entries nobody used for
    two weeks are dropped. Tests and the demo keep it in memory."""

    MAX_ENTRIES = 400
    UNUSED_AFTER = 14 * 86400.0

    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.data: dict[str, Any] = {"version": 1, "entries": {}, "limited_until": 0.0}
        if path is not None:
            with contextlib.suppress(OSError, ValueError):
                kept = json.loads(path.read_text())
                if (
                    isinstance(kept, dict)
                    and kept.get("version") == 1
                    and isinstance(kept.get("entries"), dict)
                    and isinstance(kept.get("limited_until", 0), int | float)
                ):
                    self.data.update(kept)

    def get(self, key: str) -> dict[str, Any] | None:
        entry = self.data["entries"].get(key)
        if isinstance(entry, dict):
            entry["used"] = time.time()
            return entry
        return None

    def fresh(self, entry: dict[str, Any] | None) -> bool:
        return entry is not None and time.time() - float(entry.get("at", 0)) < FRESH

    def put(self, key: str, data: Any, etag: str = "") -> None:
        now = time.time()
        self.data["entries"][key] = {"at": now, "used": now, "etag": etag, "data": data}

    def limited(self) -> bool:
        return time.time() < float(self.data.get("limited_until") or 0)

    def limit_until(self, moment: float) -> None:
        self.data["limited_until"] = min(moment, time.time() + 3600.0)

    def save(self) -> None:
        if self.path is None:
            return
        now = time.time()
        entries = {
            k: v
            for k, v in self.data["entries"].items()
            if now - float(v.get("used", 0)) < self.UNUSED_AFTER
        }
        newest = sorted(entries, key=lambda k: entries[k].get("used", 0), reverse=True)
        self.data["entries"] = {k: entries[k] for k in newest[: self.MAX_ENTRIES]}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, separators=(",", ":")))
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("release notes were not kept: %s", exc)


# -- asking ------------------------------------------------------------------------------


async def _get(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    **kw: Any,
) -> httpx.Response:
    """One answer of at most `MAX_ANSWER` bytes; a longer one is an error."""
    try:
        request = client.build_request(method, url, headers={"user-agent": AGENT,
                                                             **(headers or {})}, **kw)  # fmt: skip
        response = await client.send(request, stream=True, follow_redirects=False)
        try:
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_ANSWER:
                    raise UpstreamError("unreachable", "the answer is too large")
        finally:
            await response.aclose()
    except httpx.HTTPError as exc:
        raise UpstreamError("unreachable", str(exc) or type(exc).__name__) from exc
    # The body is decoded already: the answer no longer says how it was compressed.
    kept = [(k, v) for k, v in response.headers.multi_items()
            if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]  # fmt: skip
    return httpx.Response(response.status_code, headers=kept, content=bytes(body),
                          request=request)  # fmt: skip


def _limited(response: httpx.Response) -> bool:
    """GitHub's API refused because too many questions came from this address."""
    return response.status_code == 429 or (
        response.status_code == 403
        and (
            response.headers.get("x-ratelimit-remaining") == "0"
            or "rate limit" in response.text.lower()
        )
    )


GITHUB_HEADERS = {"accept": "application/vnd.github+json", "x-github-api-version": "2022-11-28"}


async def _api(
    client: httpx.AsyncClient,
    cache: Cache,
    key: str,
    url: str,
    params: dict[str, Any],
    lacks: Callable[[Any], bool] = lambda _data: False,
) -> tuple[Any, bool]:
    """GitHub's answer to one question: (data, False), or (None, True) when the API's
    limit is used up. Asks again only after `FRESH`, and then with the answer's ETag."""
    kept = cache.get(key)
    if (
        kept is not None
        and cache.fresh(kept)
        and not (time.time() - float(kept.get("at", 0)) > SETTLED and lacks(kept["data"]))
    ):
        return kept["data"], False
    if cache.limited():
        if kept is not None:
            return kept["data"], False
        return None, True
    headers = dict(GITHUB_HEADERS)
    if kept is not None and kept.get("etag"):
        headers["if-none-match"] = kept["etag"]
    response = await _get(client, "GET", url, headers=headers, params=params)
    if response.status_code == 304 and kept is not None:
        cache.put(key, kept["data"], kept.get("etag", ""))
        return kept["data"], False
    if _limited(response):
        with contextlib.suppress(ValueError):
            cache.limit_until(float(response.headers.get("x-ratelimit-reset", "0")))
        if not cache.limited():
            cache.limit_until(time.time() + 600)
        return (kept["data"], False) if kept is not None else (None, True)
    if response.status_code == 404:
        raise UpstreamError("not_found", key.partition(":")[2])
    if response.status_code != 200:
        raise UpstreamError("unreachable", f"GitHub answered {response.status_code}")
    try:
        data = response.json()
    except ValueError as exc:
        raise UpstreamError("unreachable", "GitHub's answer is unreadable") from exc
    cache.put(key, data, response.headers.get("etag", ""))
    return data, False


async def releases(
    client: httpx.AsyncClient, cache: Cache, repo: str, offered: Sequence[tuple[int, ...]] = ()
) -> tuple[list[Release], str]:
    """The releases of a GitHub repository, and where they came from (api or atom).
    `offered`: the versions the notes are wanted for."""

    def lacks(data: Any) -> bool:
        have = [v for r in parse_api(repo, data) if (v := tag_version(r.tag)) is not None]
        return any(not any(v[: len(w)] >= w for v in have) for w in offered)

    url = f"{API}/repos/{repo}/releases"
    found, limited = await _api(client, cache, f"releases:{repo}", url, {"per_page": 100}, lacks)
    if not limited:
        return parse_api(repo, found), "api"
    # GitHub's API allows 60 questions an hour per address without an account; the feed
    # of the releases has no such limit (see updates.selfupdate).
    key = f"atom:{repo}"
    kept = cache.get(key)
    if kept is not None and cache.fresh(kept):
        return parse_atom(repo, kept["data"]), "atom"
    response = await _get(client, "GET", f"{GITHUB}/{repo}/releases.atom")
    if response.status_code == 404:
        raise UpstreamError("not_found", repo)
    if response.status_code != 200:
        raise UpstreamError("unreachable", f"GitHub answered {response.status_code}")
    cache.put(key, response.text)
    return parse_atom(repo, response.text), "atom"


async def _cached_text(
    client: httpx.AsyncClient, cache: Cache, url: str, accept: str = "application/json"
) -> str:
    key = f"release-source:{url}"
    kept = cache.get(key)
    if cache.fresh(kept) and kept is not None:
        return str(kept["data"])
    response = await _get(client, "GET", url, headers={"accept": accept})
    if response.status_code not in (200, 404):
        raise UpstreamError(
            "unreachable", f"{response.request.url.host} answered {response.status_code}"
        )
    body = response.text if response.status_code == 200 else ""
    cache.put(key, body)
    return body


async def _forge_releases(
    client: httpx.AsyncClient, cache: Cache, host: str, repo: str
) -> list[Release]:
    gitlab = host == "gitlab.com"
    if gitlab:
        endpoint = f"https://{host}/api/v4/projects/{quote(repo, safe='')}/releases?per_page=100"
        link = f"https://{host}/{repo}/-/releases"
    else:
        endpoint = f"https://{host}/api/v1/repos/{repo}/releases?limit=50"
        link = f"https://{host}/{repo}/releases/tag"
    answer = await _cached_text(client, cache, endpoint)
    try:
        records = json.loads(answer) if answer else []
    except ValueError as exc:
        raise UpstreamError("unreachable", f"{host}'s answer is unreadable") from exc
    if not isinstance(records, list):
        raise UpstreamError("unreachable", f"{host}'s answer is unreadable")
    out = []
    for record in records:
        if not isinstance(record, dict) or record.get("draft") or record.get("prerelease"):
            continue
        tag = str(record.get("tag_name") or "")
        if not tag_version(tag):
            continue
        published = str(record.get("released_at" if gitlab else "published_at") or "")
        if gitlab and (
            record.get("upcoming_release") or published[:19] > utcnow().isoformat()[:19]
        ):
            continue
        out.append(_release_at(
            f"{link}/{quote(tag, safe='')}", tag,
            str(record.get("name") or ""),
            published, str(record.get("description" if gitlab else "body") or ""),
        ))  # fmt: skip
    return out


_CHANGE_HEADING = re.compile(r" {0,3}(#{1,6})[ \t]+(.+?)\s*#*\s*$")
_CHANGE_VERSION = re.compile(r"\[?(v?[0-9]{1,6}(?:\.[0-9]{1,6}){1,3})\]?(?=\s|$)")


def parse_changelog(text: str, url: str) -> list[Release]:
    """Split Markdown at version headings without treating fenced examples as headings."""
    out: list[Release] = []
    tag, heading, fence = "", "", ""
    level = 0
    body: list[str] = []
    for line in _tidy(text).splitlines():
        code = line.lstrip()[:3]
        if code in ("```", "~~~"):
            fence = ("" if code == fence else fence) if fence else code
        match = _CHANGE_HEADING.fullmatch(line) if not fence else None
        if match:
            depth = len(match[1])
            version = _CHANGE_VERSION.match(match[2])
            if version or (tag and depth <= level):
                if tag and any(line.strip() for line in body):
                    out.append(_release_at(url, tag, heading, "", "\n".join(body)))
                tag, heading, level = (version[1] if version else ""), match[2], depth
                body = []
                continue
        if tag:
            body.append(line)
    if tag and any(line.strip() for line in body):
        out.append(_release_at(url, tag, heading, "", "\n".join(body)))
    return out


async def _changelog(
    client: httpx.AsyncClient, cache: Cache, host: str, repo: str
) -> list[Release]:
    source = f"https://{host}/{repo}"
    for name in ("CHANGELOG.md", "CHANGES.md", "HISTORY.md"):
        if host == "github.com":
            endpoint = f"{API}/repos/{repo}/contents/{name}"
            url = f"{source}/blob/HEAD/{name}"
            accept = "application/vnd.github.raw+json"
        elif host == "gitlab.com":
            endpoint = (
                f"https://{host}/api/v4/projects/{quote(repo, safe='')}/"
                f"repository/files/{name}/raw?ref=HEAD"
            )
            url, accept = endpoint, "text/plain"
        else:
            endpoint = f"https://{host}/api/v1/repos/{repo}/raw/{name}"
            url, accept = endpoint, "text/plain"
        body = await _cached_text(client, cache, endpoint, accept)
        if found := parse_changelog(body, url):
            return found
    return []


async def advisories(
    service: vulnerability_service.Client | None,
    repo: str,
    running: tuple[int, ...],
    tag: str,
    since: str = "",
) -> list[Advisory]:
    """Advisories the running version is in: GitHub's for the repository, and OSV's for
    the repository at the tag `tag`, both from the vulnerability data service. Raises
    `UpstreamError` when neither answered."""
    if service is None:
        raise UpstreamError("vulnerability_data_unavailable", since[:40])
    found: list[list[Advisory]] = []
    problems: list[str] = []
    try:
        found.append(parse_github_advisories(await service.repository_advisories(repo), running))
    except vulnerability_service.Unavailable as exc:
        if exc.status in (404, 501):
            # A service from before repositories: its answer about the ecosystem GIT
            # would come from its own mirror alone, which may know nothing.
            raise UpstreamError("advisories_unreachable", _why(exc)) from None
        problems.append(_why(exc))
    if tag:
        query = {"package": {"ecosystem": "GIT", "name": f"{GITHUB}/{repo}"}, "version": tag}
        try:
            found.append(parse_osv(await service.osv_query(query), running))
        except vulnerability_service.Unavailable as exc:
            problems.append(_why(exc))
    if not found:
        if since:
            raise UpstreamError("vulnerability_data_unavailable", since[:40])
        raise UpstreamError("advisories_unreachable", "; ".join(dict.fromkeys(problems))[:300])
    return merged(*found)


def _why(exc: vulnerability_service.Unavailable) -> str:
    if exc.status in (404, 501):
        return tr(
            "the vulnerability data service does not answer questions about source "
            "repositories; update its application"
        )
    return tr("the vulnerability data service: {reason}", reason=exc.reason)


def _release_tag(version: str, found: list[Release]) -> str:
    """The tag of a version in the repository: the release's, or the form its other
    releases use (v1.2.3 or 1.2.3)."""
    wanted = tag_version(version)
    for r in found:
        if wanted is not None and tag_version(r.tag) == wanted and _plain(r.tag):
            return r.tag
    prefixed = sum(1 for r in found if re.fullmatch(r"v\d[\d.]*", r.tag))
    return f"v{version}" if prefixed * 2 > len(found) else version


async def revision_tag(
    client: httpx.AsyncClient, cache: Cache, repo: str, commit: str, image_tag: str
) -> str:
    """A stable version tag pointing at this exact commit, if it is unambiguous."""
    data, limited = await _api(
        client, cache, f"tags:{repo}", f"{API}/repos/{repo}/tags", {"per_page": 100}
    )
    if limited or not isinstance(data, list):
        return ""
    named = image_version(image_tag)
    matches: dict[tuple[int, ...], list[str]] = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        target = row.get("commit")
        tag = row.get("name")
        if not isinstance(target, dict) or target.get("sha") != commit or not isinstance(tag, str):
            continue
        version = tag_version(tag)
        if version and _plain(tag) and len(version) >= 3:
            if named is None or version[: len(named)] == named:
                matches.setdefault(version, []).append(tag)
    if len(matches) != 1:
        return ""
    return min(next(iter(matches.values())))


def keep_known(new: AppNotes, old: AppNotes | None) -> AppNotes:
    """Advisories that could not be asked for now stay as they were last known, for the
    same running version: no data is not "no advisories"."""
    if old is None:
        return new
    for source in new.sources:
        if source.advisories_checked or source.advisory_problem is None:
            continue
        if source.advisory_problem.code not in ("vulnerability_data_unavailable",
                                                "advisories_unreachable"):  # fmt: skip
            continue
        before = old.source_of(source.service)
        if before is not None and before.version == source.version:
            source.advisories = list(before.advisories)
    return new


async def lookup(
    w: Workload,
    news: AppUpdates,
    registry: Registry,
    adapter: Any = None,
    cache: Cache | None = None,
    vulnerabilities: vulnerability_service.Client | None = None,
    since: str = "",
) -> AppNotes:
    """Release notes for every version offered to `w`, and the advisories of the versions
    it runs. Asks each repository once, whatever the number of services. `vulnerabilities`: the
    vulnerability data service, None while there is none; `since`: since when there is
    no usable vulnerability data ("" while there is)."""
    cache = cache or Cache()
    out = AppNotes(id=w.id)
    images = [s for s in w.services if s.image]
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as client:
        for service in images:
            image = str(service.image)
            name, tag = reference(image)
            if (not tag and not pinned(image)) or name.startswith("localhost/"):
                continue
            source = Source(service=service.name)
            out.sources.append(source)
            labels: dict[str, str] = {}
            try:
                labels = await registry.labels(w.pins.get(service.name) or image)
            except RegistryError as exc:
                log.info("could not read the labels of %s: %s", image, exc)
            named = labels.get(SOURCE, "")
            repository = release_repository(named) if named else None
            source.origin = "label" if named else ""
            source.url = named
            refused: Problem | None = None
            if (
                repository is not None
                and repository[0] == "github.com"
                and packaging(image, repository[1])
            ):
                # Not the software's own releases: try the adapter, else say so.
                refused = Problem(code="packaging", detail=repository[1],
                                  subject=reference(image)[0].rsplit("/", 1)[-1])  # fmt: skip
                repository, named = None, ""
                source.url, source.origin = "", ""
            if repository is None and not named:
                repository = from_adapter(image, adapter, len(images))
                if repository:
                    source.origin = "adapter"
            source.version = exact_version(tag, labels)
            if repository is None:
                code = "not_github" if named else "no_source"
                source.notes = refused or Problem(code=code, detail=named[:200])
                continue
            host, repo = repository
            source.repository = repo
            source.url = f"https://{host}/{repo}"
            tag_from_revision = ""
            image_pin = w.pins.get(service.name) or (image if pinned(image) else "")
            if (
                host == "github.com"
                and not exact_version(tag, {})
                and image_pin
                and labels.get(REVISION)
                and source.origin == "label"
            ):
                evidence = await registry.source_revision(image_pin)
                if evidence and github_repository(evidence[0]) == repo:
                    with contextlib.suppress(UpstreamError):
                        tag_from_revision = await revision_tag(
                            client, cache, repo, evidence[1], tag
                        )
                    if tag_from_revision:
                        resolved = exact_version(tag, {VERSION: tag_from_revision})
                        source.version = resolved if source.version in ("", resolved) else ""
            offered = [
                i for i in news.items if i.service == service.name and i.kind != UpdateKind.REBUILD
            ]
            found: list[Release] = []
            try:
                if host == "github.com":
                    wanted_for = [
                        v for i in offered if (v := image_version(reference(i.candidate)[1]))
                    ]
                    found, source.via = await releases(client, cache, repo, wanted_for)
                else:
                    found, source.via = await _forge_releases(client, cache, host, repo), "api"
            except UpstreamError as exc:
                source.notes = Problem(code=exc.code, detail=exc.detail or repo)
            running = image_version(tag)
            changes: list[Release] | None = None
            for item in offered:
                wanted = image_version(reference(item.candidate)[1])
                notes = Offered(service=service.name, candidate=item.candidate)
                if running is not None and wanted is not None:
                    notes.releases, notes.more = between(running, wanted, found)
                    notes.gap = reaches_not(running, found)
                    if not any(r.body for r in notes.releases) and source.notes is None:
                        if changes is None:
                            try:
                                changes = await _changelog(client, cache, host, repo)
                            except UpstreamError as exc:
                                changes = []
                                source.notes = Problem(code=exc.code, detail=exc.detail)
                        fallback, more = between(running, wanted, changes)
                        if fallback:
                            notes.releases, notes.more = fallback, more
                            notes.gap = reaches_not(running, changes)
                            if not found:
                                source.via = "changelog"
                out.offered.append(notes)
            if host != "github.com":
                continue
            if not source.version:
                source.advisory_problem = Problem(code="version_unknown", detail=tag or image)
                continue
            version = tag_version(source.version) or ()
            try:
                source.advisories = await advisories(
                    vulnerabilities,
                    repo,
                    version,
                    tag_from_revision or _release_tag(source.version, found),
                    since,
                )
                source.advisories_checked = True
            except UpstreamError as exc:
                source.advisory_problem = Problem(code=exc.code, detail=exc.detail)
            for notes in out.offered:
                if notes.service != service.name:
                    continue
                wanted = image_version(reference(notes.candidate)[1])
                notes.fixes = [
                    a.id for a in source.advisories if wanted is not None and fixes(wanted, a.fixed)
                ]
    cache.save()
    return out


# -- what the app shows ------------------------------------------------------------------


def finding_id(target: str, advisory: Advisory, repository: str) -> str:
    """The id of the security finding an advisory makes for an application."""
    digest = hashlib.sha1(
        f"{target}|{advisory.id}|{repository}".encode(), usedforsecurity=False
    ).hexdigest()
    return f"adv-{digest[:14]}"


def shown_notes(notes: AppNotes | None, item: dict[str, Any]) -> dict[str, Any] | None:
    """The release notes of one offered version, for the Versions card: plain text in
    lines, each line with its marks. None only for a rebuild (the same version); any
    other offered version has releases or a `problem` that says why there are none."""
    if item.get("kind") == UpdateKind.REBUILD:
        return None
    service, candidate = str(item.get("service")), str(item.get("candidate"))
    source = notes.source_of(service) if notes else None
    offered = notes.notes_for(service, candidate) if notes else None
    problem = source.notes if source else None
    if problem is None and offered is None:
        # Not read for this version yet, or the last look failed.
        problem = (notes.problem if notes else None) or Problem(code="not_read")
    if problem is None and offered is not None and not offered.releases:
        problem = Problem(code="no_releases", detail=source.repository if source else "")
    releases = [
        {
            **r.model_dump(exclude={"body"}),
            "lines": marked_lines(r.body),
        }
        for r in (offered.releases if offered else [])
    ]
    found = sorted({m for r in releases for line in r["lines"] for m in line["marks"]})
    return {
        "source": (source.url or (f"{GITHUB}/{source.repository}" if source.repository else ""))
        if source
        else "",
        "via": source.via if source else "",
        "problem": explain(problem) if problem else "",
        "releases": releases,
        "more": offered.more if offered else 0,
        "marks": found,
        "fixes": offered.fixes if offered else [],
    }


def shown_advisories(
    notes: AppNotes | None, target: str, items: list[dict[str, Any]], kev: set[str]
) -> dict[str, Any]:
    """Advisories the running versions are in, which offered version fixes each, and why
    none could be matched for a service. `kev`: ids of findings known to be exploited."""
    out: list[dict[str, Any]] = []
    problems: list[dict[str, str]] = []
    if notes is None:
        return {"advisories": out, "advisory_problems": problems}
    for source in notes.sources:
        if source.advisory_problem is not None and source.repository:
            problems.append({"service": source.service, "text": explain(source.advisory_problem)})
        for a in source.advisories:
            fixed_by = next(
                (
                    i["candidate"]
                    for i in items
                    if i.get("service") == source.service
                    and (n := notes.notes_for(source.service, str(i.get("candidate")))) is not None
                    and a.id in n.fixes
                ),
                None,
            )
            out.append(
                {
                    **a.model_dump(),
                    "service": source.service,
                    "version": source.version,
                    "fixed_by": fixed_by,
                    "kev": finding_id(target, a, source.repository) in kev,
                }
            )
    return {"advisories": out, "advisory_problems": problems}


def findings(notes: AppNotes, name: str) -> list[Finding]:
    """Security findings of an application from the advisories its running versions are
    in: the same kind as the image scan's, so they are ranked with them (KEV, EPSS,
    exposure)."""
    target = f"workload/{notes.id}"
    out = []
    for source in notes.sources:
        for a in source.advisories:
            out.append(
                Finding(
                    id=finding_id(target, a, source.repository),
                    target=target,
                    kind=FindingKind.VULNERABILITY,
                    severity=Severity(a.severity),
                    title=f"{a.cve or a.id} in {source.repository}",
                    detail=a.summary,
                    cve=a.cve,
                    package=source.repository,
                    installed=source.version,
                    fixed=a.fixed,
                    recommendation=update_advice(name, a.fixed),
                )
            )
    return out


def unknown(notes: AppNotes) -> bool:
    """Whether a service's advisories could not be looked up although they could be:
    then what was known about them stays."""
    return any(
        s.repository
        and s.advisory_problem is not None
        and s.advisory_problem.code != "version_unknown"
        for s in notes.sources
    )
