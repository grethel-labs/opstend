"""Installing a name again right after it was removed with its data (#1030)."""

import pytest

from opstend import actions
from opstend.workloads import backup_ops
from test_api import client  # noqa: F401 - the fixture


class Ops:
    """The backup operations as the route uses them: what is left stays or goes."""

    def __init__(self, store, left: dict | None) -> None:
        self.store, self.left, self.asked = store, left, []

    async def finish_purges(self, *, name: str) -> None:
        self.asked.append(name)
        if self.left is None:
            self.store.delete(backup_ops.PURGE, name)
        else:
            self.store.put(backup_ops.PURGE, name, {"id": name, **self.left})


def install(client, left):  # noqa: F811
    client.rt.store.put(
        backup_ops.PURGE, "again", {"id": "again", "pending": [], "secrets": [], "forget": True}
    )
    ops = Ops(client.rt.store, left)
    client.rt.backend.backup_ops = lambda: ops
    answer = client.post(
        "/api/workloads",
        json={"adapter": "whoami", "id": "again", "name": "Again", "environment": "production"},
    )
    return ops, answer


def test_what_a_finished_removal_left_is_done_when_the_name_is_wanted(client):  # noqa: F811
    ops, answer = install(client, None)
    assert answer.status_code == 200, answer.text
    assert ops.asked == ["again"]


@pytest.mark.parametrize(
    ("left", "said"),
    [
        ({"pending": ["n9"], "secrets": []}, "still to be deleted"),
        ({"pending": [], "secrets": ["s1"]}, "the secrets store does not answer"),
    ],
)
def test_what_cannot_be_done_yet_is_named(client, left, said):  # noqa: F811
    _, answer = install(client, left)
    assert answer.status_code == 409
    assert said in answer.json()["detail"]


def test_a_sandbox_s_own_removal_is_finished_too(client):  # noqa: F811
    client.rt.store.put(backup_ops.PURGE, "again-sbx", {"id": "again-sbx", "forget": True})
    ops = Ops(client.rt.store, None)
    client.rt.backend.backup_ops = lambda: ops
    client.post("/api/workloads", json={"adapter": "whoami", "id": "again", "name": "Again"})
    assert ops.asked == ["again-sbx"]


def test_a_node_that_has_left_the_fleet_does_not_hold_the_name(client):  # noqa: F811
    """One whose document is gone, and one that still says that it left."""
    client.rt.store.put("node", "old", {"id": "old", "name": "old", "state": "left"})
    live = actions.LiveBackend(client.rt.store, {}, {}, {})
    live.write, live.vault = client.rt.write, client.rt.vault
    client.rt.backend.backup_ops = live.backup_ops
    client.rt.store.put(
        backup_ops.PURGE,
        "again",
        {"id": "again", "volumes": [], "pending": ["gone", "old"], "secrets": [], "forget": True},
    )
    answer = client.post(
        "/api/workloads",
        json={"adapter": "whoami", "id": "again", "name": "Again", "environment": "production"},
    )
    assert answer.status_code == 200, answer.text
    assert client.rt.store.get(backup_ops.PURGE, "again") is None
