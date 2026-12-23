"""The words of a refusal: a check's, without pydantic's own around them, and the sentence
an error carries for the reader."""

from __future__ import annotations


class Said(ValueError):
    """A check's whole sentence: fixed words of ours that quote nothing of what was sent,
    so the answer keeps them as they are."""


class ForReader(Exception):
    """An error that carries a sentence written for the reader in `reason`. An answer shows
    `reason`, never `str(exc)` of whatever was caught: any other error may hold a path, a
    command or an address, which belongs in the log."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def plain(msg: object) -> str:
    """A check's message without the words pydantic puts before it."""
    return str(msg).removeprefix("Value error, ")
