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


def errors(found: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Where and why, without the input or the values it was compared with."""
    return [
        {
            "loc": list(e.get("loc", ())),
            "type": str(e.get("type", "")),
            "msg": str(e.get("msg", "")),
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
