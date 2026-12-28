"""What an application remembers of its containers' images (#1076)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from opstend.adapters.runner import Result, Runner
from opstend.core.store import Store
from opstend.workloads import comeback, guest_images, plan

OLD = "sha256:" + "a" * 64
NEW = "sha256:" + "b" * 64


class Host(Runner):
    def __init__(self, answer: dict[str, Any], code: int = 0, err: str = "") -> None:
        self.answer, self.code, self.err = answer, code, err

    async def run(self, argv: list[str], **_kw: Any) -> Result:
        return Result(argv, self.code, json.dumps(self.answer), self.err)


def application() -> dict[str, Any]:
    return {
        "id": "web",
        "name": "web",
        "runtime": "proxmox-lxc",
        "services": [{"name": "server", "image": "docker.io/library/web:1"}],
        "pins": {"server": f"docker.io/library/web@{OLD}"},
    }


async def test_a_proven_digest_replaces_the_one_remembered(tmp_path: Path) -> None:
    store = Store(tmp_path / "s.db")

    async def write(command: dict[str, Any]) -> None:
        store.apply(command)

    store.put("workload", "web", application())
    found = {"pins": {"server": {"old": OLD, "new": NEW}}, "lost": []}
    assert await guest_images.heal(store, write, Host(found), "web") is True
    left = {"pins": {}, "lost": [], "later": ["server"]}
    assert await guest_images.heal(store, write, Host(left), "web") is False
    doc = store.get("workload", "web")
    assert doc and doc["pins"]["server"] == f"docker.io/library/web@{NEW}"
    assert guest_images.notes(store, "web") == []
    await guest_images.heal(store, write, Host({"pins": {}, "lost": ["server"]}), "web")
    assert "newer image" in guest_images.notes(store, "web")[0]
    await guest_images.heal(store, write, Host({"pins": {}, "lost": []}), "web")
    assert guest_images.notes(store, "web") == []
    # A server with an older release is left alone.
    await guest_images.heal(store, write, Host({}, 2, "invalid request: action"), "web")


@pytest.mark.parametrize("missing", [False, True])
async def test_images_that_cannot_be_fetched_stop_a_change_but_not_the_way_back(
    missing: bool,
) -> None:
    ran: list[str] = []

    async def run(commands: list[plan.Command]) -> None:
        ran.extend(c.describe for c in commands)
        raise RuntimeError("the registry is away")

    steps = [
        plan.Command(["x"], "fetch", fetches=True),
        plan.Command(["x"], "make"),
    ]
    if not missing:
        with pytest.raises(RuntimeError):
            await comeback.fetch(steps, Host({}), run, missing=missing)
    else:
        rest = await comeback.fetch(steps, Host({}), run, missing=missing)
        assert [c.describe for c in rest] == ["make"]
    assert ran == ["fetch"]
