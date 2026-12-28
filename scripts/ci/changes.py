"""What does this pull request need to run? Everything else runs everything.

Writes `docs_only`, `full` and the Python versions to test to $GITHUB_OUTPUT. A release and
the nightly run are always full. The merge queue is too, unless the whole group it tests,
with every entry ahead, is only documentation: what is merged has been tested in the very
state it is merged in. Only a pull request may run less than that, to show a mistake soon
without keeping the runners busy:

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
import shutil
import subprocess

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
    return [f for f in git("diff", "--name-only", "--no-renames", "-z", *span).split("\0") if f]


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


def decide(event: str) -> tuple[bool, bool]:
    """Whether only documentation changed, and whether every job has to run."""
    try:
        files = changed_files(event)
        if not files or (event == "pull_request" and asks_for_full(pull_request())):
            return False, True
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        print(f"::warning::What changed could not be told ({error}).")
        return False, True
    if all(map(is_documentation, files)):
        return True, False
    return False, event != "pull_request" or any(map(needs_full, files))


def main() -> None:
    docs_only, full = decide(os.environ["GITHUB_EVENT_NAME"])
    pythons = FOR_DOCS if docs_only else ALL if full else FOR_PULL_REQUESTS
    if docs_only:
        print("Documentation only.")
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


if __name__ == "__main__":
    main()
