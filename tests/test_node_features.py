"""What a node says it can do reaches the leader whole: a feature that is cut off
silently turns that feature off for the node (an external entry without TCP/UDP
forwarding, a node that seems to keep secrets outside OpenBao)."""

from __future__ import annotations

from opstend.cluster.node import MAX_FEATURES, features_of
from opstend.runtime import FEATURES


def test_every_feature_of_this_version_reaches_the_leader() -> None:
    assert features_of(list(FEATURES)) == list(FEATURES)


def test_there_is_room_for_more_features() -> None:
    assert len(FEATURES) <= MAX_FEATURES // 2


def test_a_report_is_bounded_and_only_names_are_kept() -> None:
    sent = [f"feature-{n}" for n in range(MAX_FEATURES + 10)]
    assert features_of(sent) == sent[:MAX_FEATURES]
    assert features_of(["x" * 100]) == ["x" * 32]
    assert features_of("fence") == []
    assert features_of(None) == []
