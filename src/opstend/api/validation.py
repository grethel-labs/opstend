"""The one answer to a request body that does not fit.

Bodies hold passwords, private keys and tokens, so the answer names each field that
does not fit and why, never what it held. FastAPI's own answer repeats the input; it
would end up in proxy logs, in a browser's developer tools and in what a model is shown.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from opstend.i18n import tr
from opstend.refusals import Said, plain


def _texts(value: Any) -> Iterable[str]:
    """The texts inside what was given."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _texts(k)
            yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


def _without(msg: str, given: Any) -> str:
    """`msg` without what was given: a check of our own may quote the value it refused
    ("... in 'x'"). Short values are taken out only where they are quoted."""
    for text in sorted(set(_texts(given)), key=len, reverse=True):
        if len(text) >= 4:
            msg = msg.replace(text, "…")
        elif text:
            msg = msg.replace(f"'{text}'", "'…'").replace(f'"{text}"', '"…"')
    return msg


def _msg(error: dict[str, Any]) -> str:
    cause = (error.get("ctx") or {}).get("error")
    if isinstance(cause, Said):
        return str(cause)
    return _without(plain(error.get("msg", "")), error.get("input"))


def errors(found: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where and why, without the input or the values it was compared with."""
    return [
        {
            "loc": list(e.get("loc", ())),
            "type": str(e.get("type", "")),
            "msg": _msg(e),
        }
        for e in found
    ]


def install(app: FastAPI, fields_only: Iterable[str] = ()) -> None:
    """Answer every refused body of `app` this way. On the paths in `fields_only` (the
    first start from a copy, before anyone signed in) the answer is a sentence that
    names the fields."""
    plain = frozenset(fields_only)

    async def refused(request: Request, exc: Exception) -> JSONResponse:
        found = exc.errors() if isinstance(exc, RequestValidationError) else []
        if request.url.path in plain:
            names = sorted({str(e["loc"][-1]) for e in found if e.get("loc")})
            text = tr("Check these fields: {fields}", fields=", ".join(names))
            return JSONResponse({"detail": text}, status_code=422)
        return JSONResponse({"detail": errors(found)}, status_code=422)

    app.add_exception_handler(RequestValidationError, refused)
