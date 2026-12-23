"""Who sent a request: a person signed in to the web app, or a program.

Written once: it decides who may approve jobs, run an untried update and relax the rule for
marked fixes.
"""

from __future__ import annotations

from fastapi import Request

from opstend.ai_tools import bridge
from opstend.api.auth import Session


def bearer_value(request: Request) -> str | None:
    """The API token or AI access a request brings, however `Bearer` is spelled."""
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header[:7].lower() == "bearer " else None


def by_program(request: Request) -> bool:
    """A token or a tool call of a model (`ai_tools.bridge`), not the web app."""
    return bearer_value(request) is not None or bridge.SESSION in request.scope


def in_person(request: Request, s: Session) -> bool:
    """Whether a person signed in to the web app asks, not a token, Zorec or another AI."""
    return not by_program(request) and not s.ai
