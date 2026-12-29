"""The demo's answer to `opstend storage-facts`: made up, the same on every host."""

from __future__ import annotations

from typing import Any

from opstend import host_storage

G = 10**9


def facts() -> dict[str, Any]:
    found = host_storage._Found()

    def add(kind: str, name: str, on: list[int], **more: Any) -> int:
        new = found.add(kind, name, on, **more)
        return new or 0  # the demo is far below the bound

    disk = add("disk", "sda", [], size=1000 * G)
    root = add("partition", "sda2", [disk], size=100 * G)
    rest = add("partition", "sda3", [disk], size=899 * G)
    group = add("group", "vg0", [rest], size=899 * G, assigned=700 * G)
    pool = add(
        "pool", "data", [group], size=700 * G, used=310 * G, assigned=900 * G,
        metadata_percent=4.0,
    )  # fmt: skip
    add(
        "volume",
        "vm-101-disk-0",
        [pool],
        size=200 * G,
        used=120 * G,
        guest={"id": "101", "name": "media"},
    )
    add("volume", "vm-102-disk-0", [pool], size=700 * G, used=190 * G, guest=None)
    add(
        "filesystem", "/", [root], size=98 * G, used=91 * G, free=2 * G, mount="/",
        fstype="ext4", holds=["system", "apps", "opstend"],
    )  # fmt: skip
    return {"format": 1, "nodes": found.nodes, "unknown": [], "truncated": False}
