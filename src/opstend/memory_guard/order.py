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
# What OpsTend does not know keeps the kernel's own value, but so large a one never comes
# before the smallest test or throwaway machine.
MOST_UNKNOWN = ADJ["test"] - 1
NEVER = -1000


def would(rows: list[dict[str, Any]], total_mb: int) -> list[dict[str, Any]]:
    """The rows with the value OpsTend would set, those ended first at the front."""
    out = []
    for r in rows:
        share = r["rss_mb"] * 1000 // max(total_mb, 1)
        if r["class"] == "unknown":
            adj = min(r["adj"], MOST_UNKNOWN - share)
        else:
            # What is never ended today stays so.
            adj = NEVER if r["adj"] == NEVER else ADJ[r["class"]]
        out.append({**r, "would_adj": adj, "would_points": share + adj})
    return sorted(out, key=lambda r: (-r["would_points"], -r["rss_mb"]))
