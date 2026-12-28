"""The order the kernel would follow once OpsTend sets it (docs/design-memory-guard.md, 4).

Pure: it computes, it writes nothing. The kernel ends the process with the most points,
about its share of the memory in thousandths plus its `oom_score_adj`.
"""

from __future__ import annotations

from typing import Any

ADJ = {
    "opstend": -950,
    "system": -900,
    "production": -600,
    "people": -300,
    "test": 400,
    "throwaway": 800,
}
# What OpsTend does not know has no entry: it keeps the kernel's own value, and nothing is
# ever written for it. So one that holds very much goes before a small test machine: ending
# that would free little, and the cause would stay.
NEVER = -1000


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
        out.append({**r, "would_adj": adj, "would_points": share + adj, "share_pct": share // 10})
    return sorted(out, key=lambda r: (-r["would_points"], -r["rss_mb"]))
