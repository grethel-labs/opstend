"""Whether a machine can give containers user ids of their own (issue #992)."""

from opstend.workloads.hostprep import gives_id_ranges

WHOLE = "         0          0 4294967295\n"
LXC = "         0     100000      65536\n"
WIDER = LXC + "     65536    1000000    1048576\n"


def test_a_whole_machine_can():
    assert gives_id_ranges(WHOLE, WHOLE, "containers:2147483647:2147483648\n", "")


def test_an_unprivileged_container_cannot():
    entry = "containers:2147483647:2147483648\n"
    assert not gives_id_ranges(LXC, LXC, entry, entry)
    assert not gives_id_ranges(LXC, LXC, "", "")
    outside = "root:65536:1048576\n"
    assert not gives_id_ranges(LXC, LXC, outside, outside)


def test_a_container_that_was_given_ranges_by_hand_can():
    given = "root:65536:1048576\ncontainers:65536:1048576\n"
    assert gives_id_ranges(WIDER, WIDER, given, given)
    assert not gives_id_ranges(WIDER, WIDER, given, "")
