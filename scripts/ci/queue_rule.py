"""Does the merge queue test every entry by itself? (scripts/ci/changes.py and gate.py)

With the grouping ALLGREEN nothing is merged whose entry ahead did not pass its own run, so
an entry may be judged by what it adds. Anything else, a setting this does not know, or an
answer that cannot be read says no. Reading it needs no more than every workflow token has.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

KNOWN = {
    "check_response_timeout_minutes",
    "grouping_strategy",
    "max_entries_to_build",
    "max_entries_to_merge",
    "merge_method",
    "min_entries_to_merge",
    "min_entries_to_merge_wait_minutes",
}


def every_entry_passes(group: dict) -> bool:
    """`group` is the `merge_group` of the event."""
    try:
        branch = group["base_ref"].removeprefix("refs/heads/")
        program = shutil.which("gh")
        if program is None:
            raise FileNotFoundError("gh")
        query = f"repos/{os.environ['GITHUB_REPOSITORY']}/rules/branches/{branch}?per_page=100"
        done = subprocess.run(
            [program, "api", query], check=True, capture_output=True, text=True, timeout=60
        )
        found = [r["parameters"] for r in json.loads(done.stdout) if r["type"] == "merge_queue"]
        return bool(found) and all(
            set(rule) <= KNOWN and rule["grouping_strategy"] == "ALLGREEN" for rule in found
        )
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
        print("::warning::The rule of the merge queue could not be read.")
        return False
