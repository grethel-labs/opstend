"""The order OpsTend would set (docs/design-memory-guard.md, 4.1): computed, nothing written."""

from __future__ import annotations

from typing import Any

from opstend.memory_guard import order


def row(name: str, kind: str, rss_mb: int, adj: int = 0) -> dict[str, Any]:
    return {"name": name, "class": kind, "rss_mb": rss_mb, "adj": adj, "kind": "vm", "id": name}


def test_who_goes_first_with_opstends_order() -> None:
    rows = [
        row("directory", "system", 4096),
        row("desk", "people", 12288),
        row("mail", "unknown", 16384),
        row("trial", "throwaway", 256),
        row("lab", "test", 512),
        row("web", "production", 2048),
    ]
    named = [r["name"] for r in order.would(rows, 65536)]
    assert named == ["trial", "lab", "mail", "desk", "web", "directory"]


def test_the_largest_unknown_never_goes_before_a_test_or_throwaway_one() -> None:
    rows = [row("huge", "unknown", 60000, adj=200), row("tiny", "test", 1)]
    first, second = order.would(rows, 65536)
    assert first["name"] == "tiny"
    assert second["would_points"] <= 399 and second["would_adj"] < 0


def test_an_ordinary_unknown_keeps_what_the_kernel_has() -> None:
    (only,) = order.would([row("mail", "unknown", 1024, adj=100)], 65536)
    assert only["would_adj"] == 100


def test_what_is_never_ended_today_stays_so() -> None:
    rows = [row("ssh", "unknown", 8, adj=-1000), row("core", "opstend", 8, adj=-1000)]
    assert [r["would_adj"] for r in order.would(rows, 1024)] == [-1000, -1000]
