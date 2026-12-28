"""The order the kernel would follow once OpsTend sets it (docs/design-memory-guard.md, 4).

Pure: it computes, it writes nothing. The kernel ends the process with the most points,
about its share of the memory in thousandths plus its `oom_score_adj`.
"""

from __future__ import annotations

import re
from typing import Any

from opstend.memory_guard import rank
from opstend.proxmox import core_guest, directory_vm

THROWAWAY_PREFIXES = ("opstend-scan-", "upd-")
WORD = re.compile(r"[A-Za-z0-9_.-]{1,100}")
ADJ = {
    # One off the design's -950 and -900 for these two (`rank.MARKS`).
    "opstend": rank.OPSTEND,
    "system": -900,
    "base": rank.BASE,
    "production": -600,
    "people": -300,
    "test": 400,
    "throwaway": 800,
}
# What OpsTend does not know has no entry: it keeps the kernel's own value, and nothing is
# ever written for it. So one that holds very much goes before a small test machine: ending
# that would free little, and the cause would stay.
NEVER = -1000


def settings(applications: dict[str, str], containers: dict[str, str],
             directory_vms: frozenset[str]) -> dict[str, Any]:  # fmt: skip
    """What the ranker of a host is given: the classes of what OpsTend made, as numbers.
    An application it does not list counts as production, by the tag of its machine."""
    named = [[f"wl-{i}", ADJ[c]] for i, c in applications.items() if c != "production" and c in ADJ]
    return {
        "format": 1,
        # The first tag a guest carries counts, as in `classes.class_of`.
        "tags": [
            [directory_vm.TAG, ADJ["system"]],
            *sorted(named),
            ["wl-", ADJ["production"]],
            ["workstation", ADJ["people"]],
            [core_guest.TAG, ADJ["opstend"]],
        ],
        "names": {
            **{n: ADJ[c] for n, c in containers.items() if c in ADJ and WORD.fullmatch(n)},
            **{n: ADJ["system"] for n in directory_vms if WORD.fullmatch(n)},
            # The proxies beside an application (`workloads.plan`, `workloads.ingress`).
            **{f"{i}-egress": ADJ[c] for i, c in applications.items() if c in ADJ},
        },
        "prefixes": [
            *([p, ADJ["throwaway"]] for p in THROWAWAY_PREFIXES),
            *([f"{i}-in-", ADJ[c]] for i, c in sorted(applications.items()) if c in ADJ),
        ],
        "services": [["opstend", ADJ["opstend"]]],
    }


def would(rows: list[dict[str, Any]], total_mb: int) -> list[dict[str, Any]]:
    """The rows with the value OpsTend would set, those ended first at the front."""
    out = []
    for r in rows:
        share = r["rss_mb"] * 1000 // max(total_mb, 1)
        if r["class"] == "unknown":
            adj = r["adj"]
        else:
            # What is never ended today stays so.
            adj = NEVER if r["adj"] == NEVER else ADJ[r["class"]]
            if r["class"] == "base":  # only ever lowered
                adj = min(adj, r["adj"])
        out.append({**r, "would_adj": adj, "would_points": share + adj, "share_pct": share // 10})
    return sorted(out, key=lambda r: (-r["would_points"], -r["rss_mb"]))
