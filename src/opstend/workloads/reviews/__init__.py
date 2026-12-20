"""Reviews of offered versions under the update rule `autonomous`
(docs/design-autonomous-updates.md).

A review proves a new version on a copy of the data (function), compares what it may do
and what is known about its images (security), reads its release notes with Zorec when
a model is set up, and decides by fixed rules whether it is taken over in the
maintenance window, waits for a person, or failed. Without a model the same review runs
in its fixed part.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from opstend.workloads import holdback

if TYPE_CHECKING:
    from opstend.runtime import Runtime

FEATURE = "update-reviews"  # in a node's feature list: it keeps update reviews
KIND = "update_review"


def old_nodes(rt: Runtime) -> list[str]:
    """Nodes that cannot read the rule `autonomous` or a review yet."""
    return holdback.old_nodes(rt, FEATURE)
