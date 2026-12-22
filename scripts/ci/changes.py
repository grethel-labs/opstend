"""Is this pull request, or this group of the merge queue, only documentation?

Writes `docs_only` and the Python versions to test to $GITHUB_OUTPUT. The list of changed
files alone decides, never a label or a title. Documentation is `docs/**/*.md`,
`mkdocs.yml` and the Markdown files at the top; anything else, a moved file's old place,
an empty list, any other event and every error mean: run everything.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

ALL = ["3.12", "3.13", "3.15"]
FOR_DOCS = ["3.13"]  # many tests read docs/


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


def main() -> None:
    try:
        files = changed_files(os.environ["GITHUB_EVENT_NAME"])
    except (OSError, subprocess.SubprocessError) as error:
        print(f"::warning::The changed files could not be listed ({error}).")
        files = []
    docs_only = bool(files) and all(map(is_documentation, files))
    print("Documentation only." if docs_only else "Every job runs.")
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"docs_only={str(docs_only).lower()}\n")
        output.write(f"pythons={json.dumps(FOR_DOCS if docs_only else ALL)}\n")


if __name__ == "__main__":
    main()
