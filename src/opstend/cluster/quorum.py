"""Who decides: the voters, what each vote weighs, and which groups of voters decide.

Every voter has a full vote (weight 2), except one: in a voter set of even size, the
voter that got its vote last has **half a vote** (weight 1). The total weight is then
odd, so whenever the voters split into two sides, exactly one side holds more than
half of it: there is never a tie. A group of voters decides when it holds more than
half of the total weight. Two such groups always share a voter (their weights add up
to more than the total), so two leaders, or two different decisions about one log
position, cannot both win. That is what Raft's majorities guarantee, and weights keep
it, because it rests only on "more than half".

In a cluster of two, the older voter decides alone when the newer one is gone. The
newer one does not decide alone: its half vote is less than half of three. It carries
on only when a person confirms that the older one is gone for good
(`opstend recovery quorum`, see disaster.rebuild): that starts a new history, which the
old voter takes over as a whole if it ever comes back.

Changing who votes, or who has the half vote, keeps the guarantee across the change
only if every group that decides before shares a voter with every group that decides
after (Raft's single-server change rests on the same thing). `overlaps` checks exactly
that, and `next_step` only ever proposes steps that pass it:

* a voter joins an odd set with the half vote: the groups that decide stay the same;
* before a voter joins, or a full voter leaves, an even set, the half vote becomes a
  full one first;
* after a voter left an odd set, the newest voter of the even rest gets the half vote;
* the voter with the half vote may leave directly: the groups that decide stay the same.

A half vote is given only when every voter in the set understands weights
(`FEATURE`); an older version counts plain majorities, which is stricter and safe.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Any

FEATURE = "half-vote"
FULL = 2
HALF = 1
# Checking every group is exact; up to this many voters it is also quick (2^n groups).
EXHAUSTIVE = 16


@dataclass(frozen=True)
class Votes:
    """A voter set and its one voter with half a vote, if any."""

    voters: tuple[str, ...]
    weak: str | None = None

    def __post_init__(self) -> None:
        voters = tuple(dict.fromkeys(self.voters))
        object.__setattr__(self, "voters", voters)
        if self.weak not in voters:
            object.__setattr__(self, "weak", None)

    @classmethod
    def of(cls, voters: Iterable[str], weak: str | None = None) -> Votes:
        return cls(tuple(voters), weak)

    def weight(self, voter: str) -> int:
        if voter not in self.voters:
            return 0
        return HALF if voter == self.weak else FULL

    @property
    def total(self) -> int:
        return sum(self.weight(v) for v in self.voters)

    def weight_of(self, group: Iterable[str]) -> int:
        return sum(self.weight(v) for v in set(group))

    def decides(self, group: Iterable[str]) -> bool:
        """Whether these voters together hold more than half of all votes."""
        return 2 * self.weight_of(group) > self.total

    def same_set(self, other: Votes) -> bool:
        return set(self.voters) == set(other.voters)

    def as_dict(self) -> dict[str, float]:
        """Each voter's vote as people count it: 1 or 0.5."""
        return {v: self.weight(v) / FULL for v in self.voters}


def _groups(voters: Sequence[str]) -> Iterable[set[str]]:
    for size in range(len(voters) + 1):
        for group in combinations(voters, size):
            yield set(group)


def overlaps(before: Votes, after: Votes) -> bool:
    """Whether every group that decides under `before` shares a voter with every group
    that decides under `after`. Only then may the cluster change from one to the other
    in one step: whoever decided under the old voters is heard by the new ones.
    """
    if before == after:
        return True
    if (
        before.weak is None
        and after.weak is None
        and len(set(before.voters) ^ set(after.voters)) <= 1
    ):
        return True  # Raft's single-server change with plain majorities
    if len(set(before.voters) | set(after.voters)) > EXHAUSTIVE:
        return False
    # A decisive group of `before` that misses some decisive group of `after` exists
    # exactly when, for one decisive group of `before`, the voters of `after` outside
    # it still decide. Deciding only grows with the group, so this covers every pair.
    for group in _groups(before.voters):
        if before.decides(group) and after.decides(set(after.voters) - group):
            return False
    return True


def settled(voters: Sequence[str], weak: str | None, newest: Callable[[Sequence[str]], str],
            weighted: bool) -> Votes:  # fmt: skip
    """The voter set as it is meant to be when nobody joins or leaves: in an even set the
    newest voter has half a vote (if weights may be used), in an odd set nobody does.
    """
    if len(voters) % 2 == 0 and voters and weighted:
        return Votes.of(voters, weak if weak in voters else newest(voters))
    return Votes.of(voters)


def next_step(
    now: Votes,
    want: Sequence[str],
    *,
    may_add: Collection[str],
    keep_last: str = "",
    newest: Callable[[Sequence[str]], str],
    weighted: Callable[[Collection[str]], bool],
) -> Votes | None:
    """The next single step from `now` toward the voters `want`, or None when there is
    nothing to do. Every step passes `overlaps`. `may_add` are the nodes that can be
    reached and given a vote; `keep_last` is the voter to remove last (the leader);
    `newest` picks the voter that got its vote last among some voters; `weighted` says
    whether every one of some voters understands half votes.
    """
    voters = list(now.voters)
    add = sorted(n for n in set(want) - set(voters) if n in may_add)
    # Others first; the leader gives up its own vote last, and only once somebody who
    # is meant to have one does.
    remove = sorted(set(voters) - set(want), key=lambda n: (n == keep_last, n))
    if remove and remove[0] == keep_last and not (set(voters) & set(want)):
        remove = []
    even = len(voters) % 2 == 0
    if add:
        joined = [*voters, add[0]]
        if even and now.weak is not None:
            return Votes.of(voters)  # the half vote becomes full before somebody joins
        if not even and weighted(joined):
            return Votes.of(joined, add[0])  # the newcomer has half a vote
        return Votes.of(joined)
    if remove and len(voters) > 1:
        gone = remove[0]
        if even and now.weak is not None and gone != now.weak:
            return Votes.of(voters)  # a full voter leaves: the half vote becomes full first
        return Votes.of([v for v in voters if v != gone])
    target = settled(voters, now.weak, newest, weighted(voters))
    return None if target == now else target


# -- the cluster's own records ---------------------------------------------------------


def newest_by_arrival(store: Any) -> Callable[[Sequence[str]], str]:
    """Picks the voter that joined the cluster last (or was restored last); the node that
    created the cluster never joined and counts as the oldest. Among voters without a
    record the later in the list counts as newer.
    """
    from opstend.disaster.guard import ARRIVALS

    arrived = json.loads(store.meta(ARRIVALS) or "{}")

    def pick(voters: Sequence[str]) -> str:
        order = {v: n for n, v in enumerate(voters)}
        return max(voters, key=lambda v: (str((arrived.get(v) or {}).get("at") or ""), order[v]))

    return pick


def understood_by(store: Any) -> Callable[[Collection[str]], bool]:
    """Whether every one of some nodes runs a version that counts half votes."""

    def check(voters: Collection[str]) -> bool:
        return all(FEATURE in ((store.get("node", v) or {}).get("features") or []) for v in voters)

    return check


def needed(votes: Votes) -> int:
    """The fewest voters that decide together."""
    group: list[str] = []
    for voter in sorted(votes.voters, key=votes.weight, reverse=True):
        group.append(voter)
        if votes.decides(group):
            break
    return len(group)


def short_without(
    votes: Votes, away: Collection[str], healthy: Collection[str]
) -> tuple[int, int] | None:
    """(healthy voters left, voters needed) when the voters in `away` going away for a
    while would leave too few to decide; None when it would not. A single voter that
    decides alone may go: nobody decides without it anyway, the cluster just waits for
    it, as with a single controller.
    """
    gone = [v for v in votes.voters if v in away]
    if not gone or (len(gone) == 1 and votes.decides(gone)):
        return None
    left = [v for v in votes.voters if v not in away and v in healthy]
    if votes.decides(left):
        return None
    return len(left), needed(votes)


def from_nodes(nodes: Iterable[dict[str, Any]], voters: Iterable[str] | None = None) -> Votes:
    """The votes as the nodes' records say (`voter`, `half_vote`), or for these voters."""
    docs = list(nodes)
    chosen = list(voters) if voters is not None else [d["id"] for d in docs if d.get("voter")]
    weak = next((d["id"] for d in docs if d.get("half_vote") and d["id"] in chosen), None)
    return Votes.of(chosen, weak)
