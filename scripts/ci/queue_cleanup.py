"""Cancel the CI runs of merge queue branches that no longer exist.

When the queue builds its entries again, the runs of the old branches stay and keep
taking runners. Cancels only unfinished `merge_group` runs of ci.yml whose
gh-readonly-queue/main/* branch is gone. If anything cannot be read, it cancels nothing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

QUEUE = "gh-readonly-queue/main/"
UNFINISHED = ("queued", "in_progress", "pending", "waiting", "requested")


def gh(*args: str) -> str:
    path = shutil.which("gh")
    if path is None:
        raise FileNotFoundError("gh")
    done = subprocess.run([path, "api", *args], check=True, capture_output=True, text=True,
                          timeout=60)  # fmt: skip
    return done.stdout


def orphaned(repository: str) -> list[int]:
    runs = []
    for status in UNFINISHED:
        query = f"?event=merge_group&status={status}&per_page=100"
        answer = gh(f"repos/{repository}/actions/workflows/ci.yml/runs{query}")
        runs += json.loads(answer)["workflow_runs"]
    # Read the branches after the runs: a run listed above already had its branch then.
    refs = gh("--paginate", f"repos/{repository}/git/matching-refs/heads/{QUEUE}",
              "--jq", ".[].ref")  # fmt: skip
    existing = set(refs.split())
    return sorted(
        {
            run["id"]
            for run in runs
            if run["event"] == "merge_group"
            and run["path"].split("@")[0] == ".github/workflows/ci.yml"
            and run["head_branch"].startswith(QUEUE)
            and f"refs/heads/{run['head_branch']}" not in existing
        }
    )


def main() -> None:
    if os.environ["GITHUB_EVENT_NAME"] != "merge_group":
        return
    repository = os.environ["GITHUB_REPOSITORY"]
    try:
        runs = orphaned(repository)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        print(f"::warning::Nothing is cancelled: GitHub could not be read ({error}).")
        return
    for run in runs:
        try:
            gh("-X", "POST", f"repos/{repository}/actions/runs/{run}/cancel")
            print(f"Cancelled run {run}: its queue branch is gone.")
        except (OSError, subprocess.SubprocessError) as error:
            print(f"::warning::Run {run} could not be cancelled ({error}).")


if __name__ == "__main__":
    main()
