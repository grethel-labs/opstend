"""A demo started long after the fixtures were imported still finds its nodes healthy."""

from datetime import UTC, datetime, timedelta

from opstend.core.store import Store
from opstend.demo import fixtures


def test_demo_nodes_are_seen_when_the_demo_is_seeded(monkeypatch):
    monkeypatch.setattr(
        fixtures,
        "NODES",
        [
            n.model_copy(update={"last_seen": datetime.now(UTC) - timedelta(hours=1)})
            for n in fixtures.NODES
        ],
    )
    store = Store()
    fixtures.load(store)
    for doc in store.list("node"):
        seen = datetime.fromisoformat(doc["last_seen"])
        assert datetime.now(UTC) - seen < timedelta(seconds=30), doc["id"]
