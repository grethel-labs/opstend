"""The order OpsTend would set (docs/design-memory-guard.md, 4.1): computed, nothing written."""

from __future__ import annotations

from typing import Any

from opstend.memory_guard import apply, order, rank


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


def test_an_unknown_that_holds_very_much_goes_before_a_small_test_machine() -> None:
    """Design 4.1 and live test 3: ending the small one would free little."""
    rows = [row("tiny", "test", 1), row("huge", "unknown", 60000, adj=200)]
    first, second = order.would(rows, 65536)
    assert (first["name"], first["would_adj"], first["share_pct"]) == ("huge", 200, 91)
    assert second["name"] == "tiny"


def test_an_ordinary_unknown_keeps_what_the_kernel_has() -> None:
    (only,) = order.would([row("mail", "unknown", 1024, adj=100)], 65536)
    assert only["would_adj"] == 100


def test_what_is_never_ended_today_stays_so() -> None:
    rows = [row("ssh", "unknown", 8, adj=-1000), row("core", "opstend", 8, adj=-1000)]
    assert [r["would_adj"] for r in order.would(rows, 1024)] == [-1000, -1000]


def test_the_settings_for_a_host_are_accepted_there() -> None:
    made = order.settings(
        {"notes": "production", "lab": "test", "id-x": "system"},
        {"lab-web": "test", "notes-db": "production"},
        frozenset({"ipa"}),
    )
    assert apply.checked(made) is made
    tags = dict(made["tags"])
    assert (tags["wl-lab"], tags["wl-id-x"], tags["wl-"]) == (400, -900, -600)
    assert "wl-notes" not in tags and made["names"]["ipa"] == -900


def test_the_ranker_is_told_the_proxies_of_an_application() -> None:
    told = order.settings({"vault": "system"}, {}, frozenset())
    assert rank._wanted(told, "container", "vault-egress", set()) == -900
    assert rank._wanted(told, "container", "vault-in-8200", set()) == -900
    assert rank._wanted(told, "container", "other-egress", set()) is None
