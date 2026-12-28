"""The required check "CI passed": did every job this change needs succeed?

Reads the `needs` of the gate job from $NEEDS. Only a pull request may leave jobs out,
and only the ones named here, for the reason scripts/ci/changes.py gave. In the merge
queue, a release and the nightly run every job must have run and succeeded. A job that is
not named here is always required.
"""

from __future__ import annotations

import json
import os
import sys

# Every job the gate waits for. One that is missing (renamed, dropped from `needs`) is red.
EVERY = {
    "changes",
    "checks",
    "mypy-extras",
    "python",
    "cluster",
    "entry",
    "rehearsal",
    "build-from-source",
    "docs",
    "browsers",
    "browsers-more",
    "package",
    "install",
    "python-move",
    "installer-lint",
}
NOT_FOR_DOCUMENTATION = {
    "cluster",
    "entry",
    "rehearsal",
    "build-from-source",
    "browsers",
    "browsers-more",
    "install",
    "python-move",
}
# Left to the merge queue; Python 3.12 and 3.13 are left out of the matrix of `python`.
NOT_ON_PULL_REQUESTS = {"browsers-more", "install", "python-move"}
ALL_PYTHONS = ["3.12", "3.13", "3.15"]


def may_be_left_out(event: str, changes: dict) -> set[str]:
    if event != "pull_request" or changes["result"] != "success":
        return set()
    if changes["outputs"].get("docs_only") == "true":
        return NOT_FOR_DOCUMENTATION
    if changes["outputs"].get("full") == "false":
        return NOT_ON_PULL_REQUESTS
    return set()


def main() -> None:
    needs = json.loads(os.environ["NEEDS"])
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    changes = needs["changes"]
    left_out = may_be_left_out(event, changes)
    bad = [f"{name} (missing)" for name in sorted(EVERY - set(needs))]
    for name, job in needs.items():
        if job["result"] != "success" and not (name in left_out and job["result"] == "skipped"):
            bad.append(f"{name} ({job['result']})")
    # A shorter list of Python versions skips no job: it has to be looked at by itself.
    if event != "pull_request":
        outputs = changes.get("outputs", {})
        if (
            outputs.get("full") != "true"
            or json.loads(outputs.get("pythons") or "[]") != ALL_PYTHONS
        ):
            bad.append("changes (not every job was asked for)")
    print(f"failed: {bad}" if bad else "all green")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
