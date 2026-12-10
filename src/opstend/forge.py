"""Addresses for source archives, pinned files and version tags on public forges."""

import re
from dataclasses import dataclass
from urllib.parse import quote

_PART = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
REPOSITORY = (
    rf"^https://(?:(?:github\.com|codeberg\.org)/{_PART}/{_PART}"
    rf"|gitlab\.com/{_PART}(?:/{_PART}){{1,7}})$"
)


@dataclass(frozen=True)
class Repository:
    host: str
    path: str

    @classmethod
    def parse(cls, address: str) -> "Repository":
        canonical = address.strip().rstrip("/").removesuffix(".git")
        if not re.fullmatch(REPOSITORY, canonical) or ".." in canonical:
            raise ValueError("invalid source repository")
        host, path = canonical.removeprefix("https://").split("/", 1)
        return cls(host, path)

    @property
    def url(self) -> str:
        return f"https://{self.host}/{self.path}"

    @property
    def api(self) -> str:
        if self.host == "gitlab.com":
            return f"https://gitlab.com/api/v4/projects/{quote(self.path, safe='')}/repository"
        if self.host == "codeberg.org":
            return f"https://codeberg.org/api/v1/repos/{self.path}"
        return f"https://api.github.com/repos/{self.path}"

    def archive(self, commit: str) -> str:
        if self.host == "gitlab.com":
            return f"{self.api}/archive.tar.gz?sha={commit}"
        if self.host == "codeberg.org":
            return f"{self.api}/archive/{commit}.tar.gz"
        return f"https://codeload.github.com/{self.path}/tar.gz/{commit}"

    def file(self, commit: str, path: str) -> str:
        if self.host == "gitlab.com":
            return f"{self.api}/files/{quote(path, safe='')}/raw?ref={commit}"
        if self.host == "codeberg.org":
            return f"{self.api}/raw/{quote(path)}?ref={commit}"
        return f"https://raw.githubusercontent.com/{self.path}/{commit}/{quote(path)}"
