"""Weighted votes: who decides, for 1-5 voters and every set of failed voters, and how the
voters change without ever letting two groups decide at once (see cluster.quorum)."""

import itertools
import random

import pytest

from opstend.cluster.quorum import FULL, HALF, Votes, next_step, overlaps, settled

NAMES = ["a", "b", "c", "d", "e", "f"]


def subsets(items):
    for size in range(len(items) + 1):
        yield from (set(c) for c in itertools.combinations(items, size))


def configurations(max_voters=5):
    """Every voter set of 1-5 voters, with every possible half vote (or none)."""
    for n in range(1, max_voters + 1):
        voters = NAMES[:n]
        yield Votes.of(voters)
        for weak in voters:
            yield Votes.of(voters, weak)


def newest(voters):
    return max(voters)  # in these tests: the later letter joined later


def everyone(_voters):
    return True


@pytest.mark.parametrize("votes", list(configurations()), ids=repr)
def test_any_two_groups_that_decide_share_a_voter(votes):
    deciding = [g for g in subsets(votes.voters) if votes.decides(g)]
    assert deciding, "the whole set always decides"
    for one, other in itertools.combinations(deciding, 2):
        assert one & other, (one, other)
    for group in deciding:
        assert group & set(votes.voters)


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5])
def test_every_failure_set_with_the_policy_weights(n):
    """What survives each possible set of failed voters, as the policy sets the weights."""
    voters = NAMES[:n]
    votes = settled(voters, None, newest, weighted=True)
    assert (votes.weak is not None) == (n % 2 == 0)
    strong = [v for v in voters if v != votes.weak]
    for failed in subsets(voters):
        alive = set(voters) - failed
        weight = sum(HALF if v == votes.weak else FULL for v in alive)
        assert votes.decides(alive) == (2 * weight > votes.total)
        # The half vote never tips the balance: what decides is a strict majority of the
        # full voters (an odd number of them).
        assert votes.decides(alive) == (2 * len(alive & set(strong)) > len(strong))


@pytest.mark.parametrize("n", [2, 4])
def test_an_even_set_never_ties(n):
    votes = settled(NAMES[:n], None, newest, weighted=True)
    assert votes.total % 2 == 1
    for side in subsets(votes.voters):
        other = set(votes.voters) - side
        assert votes.decides(side) != votes.decides(other), side


def test_two_nodes_the_older_works_alone_the_newer_does_not():
    votes = settled(["old", "new"], None, lambda vs: "new", weighted=True)
    assert votes.weak == "new"
    assert votes.decides(["old"])
    assert not votes.decides(["new"])
    assert votes.as_dict() == {"old": 1.0, "new": 0.5}


def test_without_weights_two_voters_both_must_agree():
    votes = settled(["old", "new"], None, lambda vs: "new", weighted=False)
    assert votes.weak is None
    assert not votes.decides(["old"]) and not votes.decides(["new"])


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # The half vote must become a full one before somebody joins ...
        (Votes.of("ab", "b"), Votes.of("abc")),
        # ... or before the full voter leaves.
        (Votes.of("ab", "b"), Votes.of("b")),
        (Votes.of("abcd", "d"), Votes.of("abcde")),
        (Votes.of("abcd", "d"), Votes.of("bcd")),
        # Leaving an odd set straight to a half vote would let the old majority miss it.
        (Votes.of("abc"), Votes.of("ab", "b")),
        # The half vote moves to another voter only through a full vote.
        (Votes.of("abcd", "d"), Votes.of("abcd", "c")),
        # Two members at once.
        (Votes.of("a"), Votes.of("abc")),
    ],
)
def test_unsafe_steps_are_found(before, after):
    assert not overlaps(before, after)


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (Votes.of("a"), Votes.of("ab", "b")),  # a second voter joins with half a vote
        (Votes.of("ab", "b"), Votes.of("ab")),  # the half vote becomes full
        (Votes.of("ab"), Votes.of("ab", "b")),  # and back
        (Votes.of("ab"), Votes.of("abc")),
        (Votes.of("ab", "b"), Votes.of("a")),  # the voter with half a vote leaves
        (Votes.of("abc"), Votes.of("abcd", "d")),
        (Votes.of("abc"), Votes.of("ab")),
        (Votes.of("abc", "c"), Votes.of("abc")),  # in an odd set a half vote changes nothing
    ],
)
def test_safe_steps_pass(before, after):
    assert overlaps(before, after)


def walk(start, want, may_add=NAMES, keep_last=""):
    steps, now = [], start
    for _ in range(3 * len(NAMES)):
        nxt = next_step(now, want, may_add=may_add, keep_last=keep_last, newest=newest,
                        weighted=everyone)  # fmt: skip
        if nxt is None:
            return now, steps
        assert overlaps(now, nxt), (now, nxt)
        assert len(set(now.voters) ^ set(nxt.voters)) <= 1
        steps.append(nxt)
        now = nxt
    raise AssertionError(f"no end from {start} to {want}: {steps}")


@pytest.mark.parametrize("start", list(configurations()), ids=repr)
def test_every_change_of_voters_goes_in_safe_steps_and_ends_settled(start):
    for want in subsets(NAMES[:6]):
        if not want:
            continue
        end, _ = walk(start, sorted(want))
        assert set(end.voters) == want
        assert end == settled(sorted(want), end.weak, newest, True)
        assert (end.weak is not None) == (len(want) % 2 == 0)


def test_a_second_node_joins_with_half_a_vote_in_one_step():
    _, steps = walk(Votes.of("a"), ["a", "b"])
    assert steps == [Votes.of("ab", "b")]


def test_a_third_node_joins_after_the_half_vote_became_full():
    _, steps = walk(Votes.of("ab", "b"), ["a", "b", "c"])
    assert steps == [Votes.of("ab"), Votes.of("abc")]


def test_from_three_to_two_the_newest_gets_the_half_vote_afterwards():
    _, steps = walk(Votes.of("abc"), ["a", "b"])
    assert steps == [Votes.of("ab"), Votes.of("ab", "b")]


def test_the_leader_gives_up_its_vote_last():
    end, steps = walk(Votes.of("abc"), ["c", "d"], keep_last="a")
    assert end == Votes.of("cd", "d")
    with_a = [s for s in steps if "a" in s.voters]
    assert all("b" not in s.voters for s in steps[len(with_a) - 1 :])
    end, _ = walk(Votes.of("ab", "b"), ["c"], keep_last="a")
    assert end.voters == ("c",)


def test_nobody_is_added_who_cannot_be_reached():
    assert next_step(Votes.of("a"), ["a", "b"], may_add=[], newest=newest,
                     weighted=everyone) is None  # fmt: skip


def test_an_older_version_among_the_voters_gets_no_half_vote():
    def only_a_and_b(voters):
        return set(voters) <= {"a", "b"}

    nxt = next_step(Votes.of("abc"), ["a", "b", "c", "d"], may_add="abcd", newest=newest,
                    weighted=only_a_and_b)  # fmt: skip
    assert nxt == Votes.of("abcd")
    assert next_step(nxt, "abcd", may_add="abcd", newest=newest, weighted=only_a_and_b) is None


def test_random_walks_never_take_an_unsafe_step():
    rng = random.Random(374)
    now = Votes.of("a")
    for _ in range(2000):
        want = sorted(rng.sample(NAMES, rng.randint(1, 5)))
        now, _ = walk(now, want, keep_last=rng.choice([*now.voters, ""]))
        assert set(now.voters) == set(want) or now.voters == ()


def test_votes_ignore_a_half_vote_for_somebody_who_does_not_vote():
    votes = Votes.of("ab", "z")
    assert votes.weak is None and votes.total == 4
