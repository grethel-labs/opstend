"""Addresses for source archives, pinned files and version tags on code forges.

GitHub, GitLab.com and Codeberg are known. Any other forge (a Forgejo, Gitea or GitLab of
your own) is named once with its kind (`opstend.builder.forges`); only then is it fetched
from, and only a registered one gets a credential. The credential never appears here: these
are addresses and the header a request to that forge carries.
"""

import re
from dataclasses import dataclass
from urllib.parse import quote

_PART = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
_HOST = r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?)(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,62}[A-Za-z0-9])?){0,8}(?::[0-9]{1,5})?"
REPOSITORY = (
    rf"^https://(?:(?:github\.com|codeberg\.org)/{_PART}/{_PART}"
    rf"|gitlab\.com/{_PART}(?:/{_PART}){{1,7}}"
    rf"|{_HOST}/{_PART}(?:/{_PART}){{1,7}})$"
)

GITHUB, GITLAB, GITEA = "github", "gitlab", "gitea"  # gitea: Gitea, Forgejo, Codeberg
KINDS = (GITHUB, GITLAB, GITEA)
BUILT_IN = {"github.com": GITHUB, "gitlab.com": GITLAB, "codeberg.org": GITEA}


@dataclass(frozen=True)
class Repository:
    host: str
    path: str
    kind: str = ""

    def __post_init__(self) -> None:
        if not self.kind:
            object.__setattr__(self, "kind", BUILT_IN.get(self.host, GITEA))

    @classmethod
    def parse(cls, address: str, kind: str = "") -> "Repository":
        canonical = address.strip().rstrip("/").removesuffix(".git")
        if not re.fullmatch(REPOSITORY, canonical) or ".." in canonical:
            raise ValueError("invalid source repository")
        host, path = canonical.removeprefix("https://").split("/", 1)
        host = host.lower() if host.lower() in BUILT_IN else host
        found = BUILT_IN.get(host, kind or GITEA)
        if found not in KINDS or (host in BUILT_IN and kind not in ("", found)):
            raise ValueError("invalid source repository")
        if host in ("github.com", "codeberg.org") and path.count("/") != 1:
            raise ValueError("invalid source repository")
        return cls(host, path, found)

    @property
    def known(self) -> bool:
        """GitHub, GitLab.com or Codeberg: nothing to register."""
        return self.host in BUILT_IN

    @property
    def url(self) -> str:
        return f"https://{self.host}/{self.path}"

    @property
    def api(self) -> str:
        if self.kind == GITLAB:
            return f"https://{self.host}/api/v4/projects/{quote(self.path, safe='')}/repository"
        if self.kind == GITEA:
            return f"https://{self.host}/api/v1/repos/{self.path}"
        return f"https://api.github.com/repos/{self.path}"

    def archive(self, commit: str, private: bool = False) -> str:
        if self.kind == GITLAB:
            return f"{self.api}/archive.tar.gz?sha={commit}"
        if self.kind == GITEA:
            return f"{self.api}/archive/{commit}.tar.gz"
        if private:  # codeload does not take the token; the API redirects there
            return f"{self.api}/tarball/{commit}"
        return f"https://codeload.github.com/{self.path}/tar.gz/{commit}"

    def file(self, commit: str, path: str) -> str:
        if self.kind == GITLAB:
            return f"{self.api}/files/{quote(path, safe='')}/raw?ref={commit}"
        if self.kind == GITEA:
            return f"{self.api}/raw/{quote(path)}?ref={commit}"
        return f"https://raw.githubusercontent.com/{self.path}/{commit}/{quote(path)}"

    def header(self, token: str) -> tuple[str, str]:
        """The header that carries a read-only token to this forge."""
        if self.kind == GITLAB:
            return "PRIVATE-TOKEN", token
        if self.kind == GITHUB:
            return "Authorization", f"Bearer {token}"
        return "Authorization", f"token {token}"
