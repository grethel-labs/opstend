"""What does this pull request need to run? Everything else runs everything.

Writes `docs_only`, `full` and the Python versions to test to $GITHUB_OUTPUT. A release and
the nightly run are always full. The merge queue is too, unless the whole group it tests,
with every entry ahead, is only documentation, or what this entry adds is only that and the
queue lets nothing through whose entry ahead did not pass (scripts/ci/queue_rule.py; then
`by_entry` is written too). Only a pull request may run less than that, to show a mistake
soon without keeping the runners busy:

- Documentation only (`docs/**/*.md`, `mkdocs.yml`, the Markdown files at the top) leaves
  out the jobs documentation cannot affect. Titles do not decide this.
- Otherwise Python 3.12 and 3.13, WebKit, Firefox and the installation tests are left to
  the merge queue. They run on the pull request too when it changes the web app, the
  installer, the CI, dependencies or the lowest Python version, when it comes from
  Dependabot, or when it has the label `ci:full`.

A moved file counts with its old place too. An empty list and every error mean: run
everything.
"""

from __future__ import annotations

import json
import os
import re
import runpy
import shutil
import subprocess
from pathlib import Path

RULE = Path(__file__).with_name("queue_rule.py")

ALL = ["3.12", "3.13", "3.15"]
FOR_DOCS = ["3.13"]  # many tests read docs/
FOR_PULL_REQUESTS = ["3.15"]  # what nodes run on (packaging/install.sh)
FULL_LABEL = "ci:full"
# What the merge queue would be the first to try on every system and engine.
FULL_FOLDERS = ("web/", "packaging/", ".github/", "scripts/ci/")
FULL_FILES = {"pyproject.toml", "uv.lock", "package.json", "package-lock.json"}  # anywhere
LEFT_FOR_QUEUE = (
    "Python 3.12 and 3.13, WebKit, Firefox and the installation tests run in the merge "
    f"queue. Add the label {FULL_LABEL} and re-run all jobs to run them here."
)


def git(*args: str) -> str:
    path = shutil.which("git")
    if path is None:
        raise FileNotFoundError("git")
    done = subprocess.run([path, *args], check=True, capture_output=True, text=True, timeout=60)
    return done.stdout


def changed_files(event: str) -> list[str]:
    if event == "pull_request":
        git("rev-parse", "--verify", "-q", "HEAD^2")  # the merge into the base
        span = ["HEAD^1", "HEAD"]
    elif event == "merge_group":
        span = ["origin/main...HEAD"]  # with every entry ahead in the queue
    else:
        return []
    return listed(*span)


def listed(*span: str) -> list[str]:
    return [f for f in git("diff", "--name-only", "--no-renames", "-z", *span).split("\0") if f]


def adds_only_documentation() -> bool:
    """Whether this queue entry adds only documentation to the entry ahead of it, under a
    rule that makes that one pass its own run."""
    try:
        with open(os.environ["GITHUB_EVENT_PATH"]) as event:
            group = json.load(event)["merge_group"]
        base = group["base_sha"]
        if not re.fullmatch(r"[0-9a-f]{40}", base):
            return False
        git("merge-base", "--is-ancestor", base, "HEAD")
        files = listed(base, "HEAD")
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return False
    if not files or not all(map(is_documentation, files)):
        return False
    return runpy.run_path(str(RULE))["every_entry_passes"](group)


def is_documentation(name: str) -> bool:
    if name == "mkdocs.yml":
        return True
    return name.endswith(".md") and (name.startswith("docs/") or "/" not in name)


def needs_full(name: str) -> bool:
    return name.startswith(FULL_FOLDERS) or name.rsplit("/", 1)[-1] in FULL_FILES


def pull_request() -> dict:
    """The request as the event told it, with the labels it has now: a re-run of the
    jobs keeps the event of the first run."""
    with open(os.environ["GITHUB_EVENT_PATH"]) as event:
        request = json.load(event)["pull_request"]
    try:
        query = f"repos/{os.environ['GITHUB_REPOSITORY']}/issues/{request['number']}/labels"
        program = shutil.which("gh")
        if program is None:
            raise FileNotFoundError("gh")
        done = subprocess.run(
            [program, "api", query], check=True, capture_output=True, text=True, timeout=60
        )
        request["labels"] = [*request["labels"], *json.loads(done.stdout)]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"::warning::The labels of today could not be read ({error}).")
    return request


def asks_for_full(request: dict) -> bool:
    return request["user"]["login"] == "dependabot[bot]" or any(
        label["name"] == FULL_LABEL for label in request["labels"]
    )


def decide(event: str) -> tuple[bool, bool, bool]:
    """Whether only documentation changed, whether every job has to run, and whether the
    first is said of this queue entry alone."""
    try:
        files = changed_files(event)
        if not files or (event == "pull_request" and asks_for_full(pull_request())):
            return False, True, False
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        print(f"::warning::What changed could not be told ({error}).")
        return False, True, False
    if all(map(is_documentation, files)):
        return True, False, False
    if event == "merge_group" and adds_only_documentation():
        return True, False, True
    return False, event != "pull_request" or any(map(needs_full, files)), False


def main() -> None:
    docs_only, full, by_entry = decide(os.environ["GITHUB_EVENT_NAME"])
    pythons = FOR_DOCS if docs_only else ALL if full else FOR_PULL_REQUESTS
    if docs_only:
        print("This entry adds only documentation." if by_entry else "Documentation only.")
    elif full:
        print("Every job runs.")
    else:
        print(f"::notice title=Left for the merge queue::{LEFT_FOR_QUEUE}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a") as page:
                page.write(f"### Left for the merge queue\n\n{LEFT_FOR_QUEUE}\n")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"docs_only={str(docs_only).lower()}\n")
        output.write(f"full={str(full).lower()}\n")
        output.write(f"pythons={json.dumps(pythons)}\n")
        if by_entry:
            output.write("by_entry=true\n")


if __name__ == "__main__":
    main()
