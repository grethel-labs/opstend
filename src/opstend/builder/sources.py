"""What the model may read about a project.

A public GitHub repository at one exact commit, and/or text a person pastes (for
example the installation page of software that has no repository). OpsTend fetches
nothing else: no arbitrary addresses, and nothing the model asks for.

All of it is untrusted. It is data for the model, never instructions to OpsTend.
"""

from __future__ import annotations

import re
from urllib.parse import quote

import httpx

from opstend.deploy import analyzer
from opstend.forge import Repository
from opstend.i18n import tr

MAX_FILES = 14
MAX_FILE = 64 * 1024
MAX_TOTAL = 160 * 1024
MAX_NOTES = 32 * 1024

REPOSITORY = re.compile(r"https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?")

# Lower number = read first. Anything not listed is not read.
WANTED: tuple[tuple[int, str], ...] = (
    (0, r"(docker-)?compose(\.ya?ml)"),
    (1, r"README\.md"),
    (2, r"(Container|Docker)file"),
    (3, r"\.env(\.example|\.sample)|example\.env"),
    (4, r"(docker|deploy|deployment|contrib|examples?)/([\w-]+/)?[\w.-]*compose[\w.-]*\.ya?ml"),
    (4, r"[\w.-]*compose[\w.-]*\.ya?ml"),
    (4, r"(([\w-]+)/){0,2}[\w-]*compose[\w-]*/[\w.-]+\.ya?ml"),
    (5, r"(docker|deploy|deployment)/(README\.md|\.env[\w.]*|(Container|Docker)file)"),
    (
        6,
        r"docs?/([\w-]+/)?[\w.-]*(docker|install|self-?host|deploy|config|environment)[\w.-]*\.mdx?",
    ),
    (7, r"package\.json|pyproject\.toml|requirements\.txt|go\.mod|Cargo\.toml"),
)


class SourceError(ValueError):
    pass


def _name(part: str) -> str:
    """An owner or repository name: letters and digits, separated by `.`, `_` or `-`.

    These become parts of the addresses OpsTend fetches, so nothing else gets through.
    """
    out = []
    for piece in re.split(r"([._-])", part):
        if piece.isascii() and piece.isalnum():  # noqa: SIM114 - one check per branch
            out.append(piece)
        elif piece in ("", ".", "_", "-"):
            out.append(piece)
        else:
            raise SourceError(tr("Invalid repository URL"))
    name = "".join(out)
    if not name or name.startswith("."):
        raise SourceError(tr("Invalid repository URL"))
    return name


def select(paths: list[str]) -> list[str]:
    ranked = []
    for path in paths:
        for rank, pattern in WANTED:
            if re.fullmatch(pattern, path, re.I):
                ranked.append((rank, path.count("/"), len(path), path))
                break
    return [item[-1] for item in sorted(ranked)[:MAX_FILES]]


async def fetch_github(
    url: str, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[dict[str, str], str]:
    """The relevant files of a public repository, all from the same commit."""
    match = REPOSITORY.fullmatch(url.strip())
    if not match:
        raise SourceError(tr("Only https://github.com/<owner>/<repo> URLs are supported yet"))
    owner, repo = (_name(part) for part in match.groups())
    api = f"https://api.github.com/repos/{owner}/{repo}"
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        head = await client.get(f"{api}/commits/HEAD")
        if head.status_code != 200:
            raise SourceError(tr("Repository not found or not public"))
        sha = str(head.json().get("sha", ""))
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise SourceError(tr("Repository not found or not public"))
        tree = await client.get(f"{api}/git/trees/{sha}", params={"recursive": "1"})
        if tree.status_code == 200:
            paths = select(
                [
                    str(e["path"])
                    for e in tree.json().get("tree", [])
                    if e.get("type") == "blob" and int(e.get("size") or 0) < 4 * MAX_FILE
                ]
            )
        else:
            paths = list(analyzer.INTERESTING)
        files: dict[str, str] = {}
        total = 0
        for path in paths:
            response = await client.get(
                f"https://raw.githubusercontent.com/{owner}/{repo}/{sha}/{quote(path)}"
            )
            if response.status_code != 200:
                continue
            text = response.text[: min(MAX_FILE, MAX_TOTAL - total)]
            if not text:
                break
            files[path] = text
            total += len(text)
    return files, sha


def fit(files: dict[str, str], budget: int) -> dict[str, str]:
    """Shorten files so that together they fit in `budget` characters.

    Files come in order of importance. Each gets an equal share of what is left, so
    a long README cannot push the compose file out, and what short files do not use
    goes to the others.
    """
    out: dict[str, str] = {}
    left = budget
    items = list(files.items())
    for index, (path, text) in enumerate(items):
        share = max(left // (len(items) - index), 0)
        if index < 2:  # the compose file and the README matter most
            share = max(share, min(left, budget * 2 // 5))
        if share < 200:
            continue
        cut = text if len(text) <= share else text[:share] + "\n[… shortened]"
        out[path] = cut
        left -= min(len(text), share)
    return out


def source_repository(repository: str) -> Repository:
    try:
        found = Repository.parse(repository)
    except ValueError as exc:
        raise SourceError(
            tr("Use a public GitHub, GitLab.com, or Codeberg repository URL.")
        ) from exc
    if not found.known:
        raise SourceError(
            tr(
                "{host} is a forge of your own: OpsTend reads its files only while it builds, "
                "on the host that builds.",
                host=found.host[:80],
            )
        )
    return found


async def _read_file(client: httpx.AsyncClient, url: str) -> str | None:
    async with client.stream("GET", url) as response:
        if response.status_code != 200:
            return None
        body = bytearray()
        async for part in response.aiter_bytes(chunk_size=MAX_FILE):
            body.extend(part)
            if len(body) >= MAX_FILE:
                break
    return body.decode("utf-8", errors="replace")


async def fetch_public(
    url: str, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[dict[str, str], str]:
    repo = source_repository(url)
    if repo.host == "github.com":
        return await fetch_github(repo.url, transport)
    gitlab = repo.host == "gitlab.com"
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        endpoint = f"{repo.api}/commits/HEAD" if gitlab else f"{repo.api}/commits?limit=1"
        head = await client.get(endpoint)
        if head.status_code != 200:
            raise SourceError(tr("Repository not found or not public"))
        data = head.json()
        if gitlab:
            sha = data.get("id", "") if isinstance(data, dict) else ""
        else:
            first = data[0] if isinstance(data, list) and data else None
            sha = first.get("sha", "") if isinstance(first, dict) else ""
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise SourceError(tr("Repository not found or not public"))
        tree_url = (
            f"{repo.api}/tree?ref={sha}&recursive=true&per_page=100"
            if gitlab
            else f"{repo.api}/git/trees/{sha}?recursive=true"
        )
        tree = await client.get(tree_url)
        paths = list(analyzer.INTERESTING)
        if tree.status_code == 200:
            data = tree.json()
            entries = data if gitlab else (data.get("tree", []) if isinstance(data, dict) else [])
            if isinstance(entries, list):
                paths = list(dict.fromkeys([
                    *select([str(row["path"]) for row in entries if isinstance(row, dict)
                             and row.get("type") == "blob" and "path" in row]),
                    *paths,
                ]))[:MAX_FILES]  # fmt: skip
        files: dict[str, str] = {}
        total = 0
        for path in paths:
            text = (await _read_file(client, repo.file(sha, path)) or "")[: MAX_TOTAL - total]
            if text:
                files[path] = text
                total += len(text)
            if total >= MAX_TOTAL:
                break
    return files, sha


async def fetch_file(
    repository: str,
    commit: str,
    path: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """One file of a repository at one exact commit (a Containerfile, for a build)."""
    repo = source_repository(repository)
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SourceError(tr("A build needs the exact commit."))
    if not re.fullmatch(r"[\w.@+-]+(/[\w.@+-]+)*", path) or ".." in path.split("/"):
        raise SourceError(tr("{path} is not a path inside the repository.", path=path[:80]))
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        text = await _read_file(client, repo.file(commit, path))
    if text is None:
        raise SourceError(tr("{path} is not in the repository.", path=path[:80]))
    return text


async def tags(
    repository: str, transport: httpx.AsyncBaseTransport | None = None
) -> list[tuple[str, str]]:
    """(tag, commit) of the repository's newest tags."""
    repo = source_repository(repository)
    params = {"limit": "50"} if repo.host == "codeberg.org" else {"per_page": "100"}
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        response = await client.get(f"{repo.api}/tags", params=params)
    if response.status_code != 200:
        raise SourceError(tr("Repository not found or not public"))
    out = []
    for item in response.json() if isinstance(response.json(), list) else []:
        name = str(item.get("name", ""))
        sha = str((item.get("commit") or {}).get("id" if repo.host == "gitlab.com" else "sha", ""))
        if re.fullmatch(r"[0-9a-f]{40}", sha) and re.fullmatch(r"[\w.+-]{1,128}", name):
            out.append((name, sha))
    return out


async def release(
    repository: str, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[str, str] | None:
    """(tag, commit) of the newest release version, if the project tags any."""
    from opstend.workloads.registry import newest

    found = dict(await tags(repository, transport))
    best = newest(list(found), limit=1)
    return (best[0], found[best[0]]) if best else None
