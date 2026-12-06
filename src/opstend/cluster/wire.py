"""What may travel between nodes: plain JSON, as the cluster's transport sends it.

Every change of the cluster's data goes into the Raft log and from there to every
other node as JSON (UTF-8, no NaN). A command that cannot be sent like that must never
reach the log: the leader would keep it there and fail to send anything after it, to
every follower, until another node took over the lead. So `plain` is applied before a
command is proposed. It refuses what cannot be sent, saying where it is, and gives the
command in exactly the form the other nodes will receive, so that the leader applies
the same data as everyone else.
"""

from __future__ import annotations

import json
import math
from typing import Any

from opstend.i18n import tr


class Unsendable(ValueError):
    """A command holds something that cannot travel between nodes."""

    def __init__(self, where: str, what: str) -> None:
        super().__init__(
            tr(
                "This change could not be stored in the cluster: {where} holds {what}. "
                "Nothing was stored.",
                where=where or "-",
                what=what,
            )
        )
        self.where, self.what = where, what


def dumps(value: Any) -> bytes:
    """The bytes the transport sends (like httpx: UTF-8, no NaN, compact)."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def plain(command: Any) -> Any:
    """`command` as the other nodes receive it, or `Unsendable`."""
    try:
        return json.loads(dumps(command))
    except (TypeError, ValueError, RecursionError):
        where, what = _first_problem(command, "")
        raise Unsendable(where, what) from None


def _first_problem(value: Any, where: str) -> tuple[str, str]:
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                return where, tr("a key that is not text ({kind})", kind=type(key).__name__)
            found = _first_problem(item, f"{where}.{key}" if where else key)
            if found[1]:
                return found
        return where, ""
    if isinstance(value, (list, tuple)):
        for n, item in enumerate(value):
            found = _first_problem(item, f"{where}[{n}]")
            if found[1]:
                return found
        return where, ""
    if isinstance(value, str):
        try:
            value.encode()
        except UnicodeEncodeError:
            return where, tr("text that is not valid UTF-8")
        return where, ""
    if isinstance(value, float) and not math.isfinite(value):
        return where, tr("a number that is not finite ({value})", value=value)
    if value is None or isinstance(value, (bool, int, float)):
        return where, ""
    return where, tr("data that is not plain ({kind})", kind=type(value).__name__)
