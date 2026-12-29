"""The demo's answer to `opstend memory-facts`: made up, the same on every host."""

from __future__ import annotations

import time
from typing import Any


def _group(
    kind: str, ident: str, name: str, rss_mb: int, score: int, adj: int = 0, *tags: str
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": ident,
        "name": name,
        "tags": list(tags),
        "rss_mb": rss_mb,
        "score": score,
        "adj": adj,
        "processes": 1,
    }


def _guest(vmid: str, name: str, adj: int | None, *tags: str) -> dict[str, Any]:
    return {"kind": "vm", "id": vmid, "name": name, "tags": list(tags),
            "running": adj is not None, "adj": adj}  # fmt: skip


TAKEOVER = {
    "form": "ok",
    "units": ["vm-priorities.timer", "vm-priorities.service"],
    "files": [],
    "sum": "0" * 64,
    "extra": [],
    "guests": [
        _guest("100", "directory", -900, "opstend-directory"),
        _guest("104", "mail-server", -600),
        _guest("108", "old-build", None),
    ],
    "kept": [
        {"path": "/system.slice/ai.service", "adj": 700, "except": [{"name": "shell", "adj": 200}]}
    ],
}


def found(host_id: str, switched: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        **({"takeover": TAKEOVER} if host_id == "linux:nuc-a" else {}),
        "format": 1,
        "systemd": True,
        "ours": bool((switched or {}).get("on")),
        "early": bool((switched or {}).get("early")),
        "about": {"soft": 6, "hard": 2, "soft_mb": 6144, "hard_mb": 2048},
        "earlyoom": {"installed": False, "settings": None},
        # One machine has a setup of its own, which OpsTend leaves alone.
        "writers": ["/etc/systemd/system/vm-priorities.service"]
        if host_id == "linux:nuc-a"
        else [],
        "slices": [{"name": "ai.slice", "high": "40G", "max": "48G"}],
    }


def facts(_host_id: str) -> dict[str, Any]:
    now = int(time.time())
    return {
        "format": 1,
        "at": now,
        "memory": {
            "total_mb": 65536,
            "available_mb": 14336,
            "gtt_used_mb": 8192,
            "gtt_total_mb": 32768,
        },
        "groups": [
            _group("vm", "104", "mail-server", 16384, 912),
            _group("vm", "101", "desk", 12288, 850, 0, "opstend-vm", "workstation"),
            _group("vm", "100", "directory", 4096, 640, 0, "opstend-directory"),
            _group("process", "4711", "cc1plus", 3072, 610),
            _group("service", "opstend-agent.service", "opstend-agent.service", 256, 2, -500),
            {**_group("service", "cron.service", "cron.service", 16, 1), "base": "yes"},
            {**_group("service", "search.service", "search.service", 6144, 640), "base": "big"},
        ],
        "promised": {"most_mb": 24576, "least_mb": 12288, "guests": 2},
        "left_out": {"groups": 42, "rss_mb": 2048},
        "guard": {"earlyoom": False, "oomd": False},
        "events": [
            {
                "at": now - 3600,
                "pid": 312,
                "name": "cc1plus",
                "rss_mb": 2900,
                "limit": False,
                "held": [
                    {
                        "kind": "vm",
                        "id": "104",
                        "name": "mail-server",
                        "mb": 16384,
                        "vram_mb": 0,
                        "grew_mb": 0,
                        "minutes": 55,
                    },
                    {
                        "kind": "other",
                        "id": "",
                        "name": "session-*.scope",
                        "mb": 14336,
                        "vram_mb": 0,
                        "grew_mb": 9216,
                        "minutes": 55,
                    },
                ],
            }
        ],
    }
