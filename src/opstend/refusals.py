"""The words of a refused check, without pydantic's own around them."""

from __future__ import annotations


class Said(ValueError):
    """A check's whole sentence: fixed words of ours that quote nothing of what was sent,
    so the answer keeps them as they are."""


def plain(msg: object) -> str:
    """A check's message without the words pydantic puts before it."""
    return str(msg).removeprefix("Value error, ")
