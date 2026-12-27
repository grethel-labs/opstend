"""A node's address: the one a confirmed change of address recorded, else its
configuration's (#923). One place says it, so nothing writes an old one back."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

from opstend.cluster import addresses

SRC = Path(__file__).resolve().parents[1] / "src" / "opstend"


def store(followed=None):
    value = json.dumps(followed) if followed else None
    return SimpleNamespace(meta=lambda key: value if key == addresses.META else None)


def test_the_configuration_says_it_until_a_change_was_confirmed():
    assert addresses.of(store(), "node-a", "10.0.0.5") == "10.0.0.5"
    assert addresses.of(store({"node-b": "10.0.0.9"}), "node-a", "10.0.0.5") == "10.0.0.5"


def test_a_confirmed_change_counts_before_the_configuration():
    assert addresses.of(store({"node-a": "10.0.0.9"}), "node-a", "10.0.0.5") == "10.0.0.9"


# Where the configured address itself is meant: before there is a cluster to ask (install,
# the command line, a join), or to compare the file with what was confirmed.
READS_THE_FILE = {
    "cli.py": 2,
    "cluster/own_address.py": 1,  # tells its own machine apart from a configured one
    "disaster/cli.py": 1,
    "integrations.py": 1,
    "runtime.py": 4,  # what a join says of itself (twice), the first certificate, `my_address`
}


def test_nobody_else_reads_the_configured_address():
    found = {}
    for path in SRC.rglob("*.py"):
        count = len(re.findall(r"(?:\b(?:config|cfg)|\))\.node\.address\b", path.read_text()))
        if count:
            found[path.relative_to(SRC).as_posix()] = count
    assert found == READS_THE_FILE
