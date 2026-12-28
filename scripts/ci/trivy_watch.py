"""Say when upstream has a newer Trivy than the pinned one: one issue per release.

Nothing is changed here. A new version is taken over by a person's pull request, after its
signature and digests were checked (docs/ci-scanning.md).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

INSTALL = Path(__file__).with_name("install-trivy.sh")


def pinned() -> str:
    found = re.search(r"^VERSION=(\d+\.\d+\.\d+)$", INSTALL.read_text(), re.MULTILINE)
    if not found:
        raise ValueError("no pinned version in install-trivy.sh")
    return found[1]


def newer(tag: str, current: str) -> str | None:
    """The version of a release tag, when it is later than `current`."""
    found = re.fullmatch(r"v(\d+\.\d+\.\d+)", tag)
    if not found:
        raise ValueError(f"not a release tag: {tag!r}")

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split("."))

    return found[1] if key(found[1]) > key(current) else None


def title(version: str) -> str:
    return f"Trivy {version} is released: check it and move the pin"


def wanted(name: str, issues: list[dict]) -> bool:
    """Whether no issue of this name exists yet, open or closed."""
    return all(issue.get("title") != name for issue in issues)


def gh(*args: str) -> str:
    program = shutil.which("gh")
    if program is None:
        raise FileNotFoundError("gh")
    done = subprocess.run([program, *args], check=True, capture_output=True, text=True, timeout=60)
    return done.stdout


def main() -> int:
    release = json.loads(gh("api", "repos/aquasecurity/trivy/releases/latest"))
    version = newer(str(release["tag_name"]), pinned())
    if version is None:
        print(f"Trivy {pinned()} is the latest release.")
        return 0
    name = title(version)
    found = json.loads(
        gh("issue", "list", "--state", "all", "--search", f'"{name}" in:title', "--json", "title")
    )
    if not wanted(name, found):
        print(f"already reported: {name}")
        return 0
    body = (
        f"Pinned: {pinned()}. Released: {version}.\n\n"
        "Do not take it over unchecked: verify the image with `opstend verify-scanner "
        "--version <version> --index <digest>` and the release archive's signature, read "
        "upstream's security advisories, run it once on a lab node, then move every pin "
        "together (docs/ci-scanning.md, *A new release*)."
    )
    print(gh("issue", "create", "--title", name, "--body", body))
    return 0


if __name__ == "__main__":
    sys.exit(main())
