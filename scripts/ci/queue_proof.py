"""Has the merge queue already passed the commit that is being released?

The queue moves `main` forward to the very commit it has tested, so the release does not
need to test it a second time. Writes `proven=true` to $GITHUB_OUTPUT only when GitHub's
own record shows this: every merge queue run of ci.yml in this repository for this commit
has finished successfully, on the same tree, with no job left out. In every other case
(no run, a run that did not succeed or left jobs out, an answer that cannot be read, waiting too long) it writes `proven=false`
and the release runs the whole suite. It never fails the job.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

ASKS = 12  # The queue merges as soon as "CI passed" is green; the run may still be ending.

# The jobs a queue run skips when nothing is wrong (tests/test_queue_proof_skips.py holds
# this against ci.yml). Any other job left out makes the run no proof.
LEFT_OUT = (
    "Dependency review",  # pull requests only
    "Trivy could not check",  # runs, and fails, only where Trivy could not check
)


def output_of(program: str, *args: str) -> str:
    path = shutil.which(program)
    if path is None:
        raise FileNotFoundError(program)
    done = subprocess.run([path, *args], check=True, capture_output=True, text=True, timeout=60)
    return done.stdout.strip()


def queue_runs(repository: str, sha: str) -> list[dict]:
    query = f"?event=merge_group&head_sha={sha}&per_page=100"
    answer = output_of("gh", "api", f"repos/{repository}/actions/workflows/ci.yml/runs{query}")
    return json.loads(answer)["workflow_runs"]


def ran_in_full(run: dict, repository: str) -> bool:
    """A queue run that left jobs out (documentation only) does not prove a release."""
    query = f"repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100"
    answer = json.loads(output_of("gh", "api", query))
    return answer["total_count"] == len(answer["jobs"]) and all(
        job["conclusion"] != "skipped" or job["name"] in LEFT_OUT for job in answer["jobs"]
    )


def passed(run: dict, repository: str, sha: str, tree: str) -> bool:
    return (
        run["event"] == "merge_group"
        and run["status"] == "completed"
        and run["conclusion"] == "success"
        and run["head_sha"] == sha
        and run["head_commit"]["tree_id"] == tree
        and (run["head_repository"] or {}).get("full_name") == repository
        and run["head_branch"].startswith("gh-readonly-queue/main/")
    )


def proven() -> bool:
    repository, sha = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    tree = output_of("git", "rev-parse", f"{sha}^{{tree}}")
    pause = float(os.environ.get("PROOF_PAUSE", "10"))
    for ask in range(ASKS):
        runs = queue_runs(repository, sha)
        if not any(run["status"] != "completed" for run in runs):
            break
        if ask + 1 < ASKS:
            time.sleep(pause)
    if not runs or not all(
        passed(run, repository, sha, tree) and ran_in_full(run, repository) for run in runs
    ):
        print(f"No merge queue run proves {sha}: the release runs the whole suite.")
        return False
    for run in runs:
        print(f"The merge queue passed {sha}: {run['html_url']}")
    return True


def main() -> None:
    try:
        result = proven()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as error:
        print(f"::warning::The merge queue runs could not be read ({error}).")
        result = False
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        output.write(f"proven={str(result).lower()}\n")


if __name__ == "__main__":
    main()
