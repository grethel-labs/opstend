"""Changes as the other nodes of a cluster receive them: through the real transport."""

from __future__ import annotations

import json
from typing import Any

from opstend import i18n
from opstend.cluster import wire
from opstend.cluster.consensus import AppendRequest, Entry
from opstend.cluster.transport import decode_append, encode


def sent(command: dict[str, Any]) -> dict[str, Any]:
    """`command` after the leader sent it to a follower in a log entry."""
    request = AppendRequest(1, "leader", 0, 0, [Entry(1, command)], 0, 0)
    return decode_append(json.loads(wire.dumps(encode(request)))).entries[0].command


def followed(command: dict[str, Any]) -> dict[str, Any]:
    """`command` as a follower gets it; it must read the same there, in every language."""
    there = sent(command)
    for lang in i18n.languages():
        assert i18n.localize(there, lang) == i18n.localize(command, lang), (lang, command)
    return there
