"""Say that the nightly full CI run on `main` failed: one issue, however often it fails.

Opens the issue, or comments on the one still open; it never closes one. The text holds
only the link to the run and the names of the jobs that failed, nothing from their logs.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

TITLE = "The nightly full CI run on main fails"


def gh(*args: str, text: str | None = None) -> str:
    path = shutil.which("gh")
    if path is None:
        raise FileNotFoundError("gh")
    done = subprocess.run(
        [path, *args], input=text, check=True, capture_output=True, text=True, timeout=60
    )
    return done.stdout


def failed_jobs(repository: str, run: str) -> list[str]:
    try:
        return gh(
            "api", "--paginate", f"repos/{repository}/actions/runs/{run}/jobs?per_page=100",
            "--jq", '.jobs[] | select(.conclusion == "failure") | .name',
        ).splitlines()  # fmt: skip
    except subprocess.SubprocessError:
        return []


def main() -> None:
    repository, run = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_RUN_ID"]
    lines = [f"Run: {os.environ['GITHUB_SERVER_URL']}/{repository}/actions/runs/{run}"]
    names = failed_jobs(repository, run)
    if names:
        lines += ["", "Failed jobs:", *(f"- {name}" for name in names)]
    body = "\n".join(lines) + "\n"
    found = json.loads(
        gh("issue", "list", "--repo", repository, "--state", "open", "--search",
           f'in:title "{TITLE}"', "--json", "number,title")
    )  # fmt: skip
    number = next((issue["number"] for issue in found if issue["title"] == TITLE), None)
    if number is None:
        gh("issue", "create", "--repo", repository, "--title", TITLE, "--body-file", "-", text=body)
    else:
        gh("issue", "comment", str(number), "--repo", repository, "--body-file", "-", text=body)


if __name__ == "__main__":
    main()
