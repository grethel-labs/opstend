"""The required check "CI passed": did every job this change needs succeed?

Reads the `needs` of the gate job from $NEEDS. A skipped job passes only if the change is
only documentation (scripts/ci/changes.py) and the job is one documentation does not need.
"""

from __future__ import annotations

import json
import os
import sys

NOT_FOR_DOCUMENTATION = {
    "cluster",
    "entry",
    "rehearsal",
    "build-from-source",
    "browsers",
    "install",
    "python-move",
}


def main() -> None:
    needs = json.loads(os.environ["NEEDS"])
    changes = needs["changes"]
    docs_only = changes["result"] == "success" and changes["outputs"].get("docs_only") == "true"
    bad = []
    for name, job in needs.items():
        left_out = docs_only and name in NOT_FOR_DOCUMENTATION
        if job["result"] != "success" and not (left_out and job["result"] == "skipped"):
            bad.append(f"{name} ({job['result']})")
    print(f"failed: {bad}" if bad else "all green")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
