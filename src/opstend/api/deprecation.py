"""Operations that a later major version removes, announced in every answer.

`Deprecation` (RFC 9745) says since when, `Sunset` (RFC 8594) from when on it is gone,
and a `Link` with `rel="deprecation"` where to read about it. Nothing was deprecated in
1.0; see docs/compatibility.md for what was since.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from email.utils import format_datetime

from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.requests import Request
from starlette.responses import Response

DOCS = "https://grethel-labs.github.io/opstend/compatibility/"


@dataclass(frozen=True)
class Deprecated:
    since: date
    sunset: date | None = None
    instead: str = ""  # what to use, for the reference


# (method, path as declared) -> since when. Example: ("GET", "/api/old"): Deprecated(...)
DEPRECATED: dict[tuple[str, str], Deprecated] = {
    # Network modules became network sources; the list is the same.
    ("GET", "/api/network/modules"): Deprecated(
        since=date(2026, 12, 4), instead="GET /api/network/sources"
    ),
    # OpsTend no longer has a lookup of its own to fall back to; the option is ignored.
    ("PUT", "/api/vulnerability-data"): Deprecated(
        since=date(2026, 12, 6), instead="nothing: there is no fallback any more"
    ),
}


def _at(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def headers(entry: Deprecated) -> dict[str, str]:
    out = {
        "Deprecation": f"@{int(_at(entry.since).timestamp())}",
        "Link": f'<{DOCS}>; rel="deprecation"; type="text/html"',
    }
    if entry.sunset is not None:
        out["Sunset"] = format_datetime(_at(entry.sunset), usegmt=True)
    return out


def mark(request: Request, response: Response) -> None:
    route = request.scope.get("route")
    if not DEPRECATED or not isinstance(route, APIRoute):
        return
    entry = DEPRECATED.get((request.method, route.path))
    if entry is not None:
        for name, value in headers(entry).items():
            if name == "Link" and "link" in response.headers:
                response.headers["Link"] = response.headers["link"] + ", " + value
            else:
                response.headers[name] = value


def flag_in_openapi(app: FastAPI) -> None:
    """The API description marks them too (`deprecated: true`)."""
    for route in app.routes:
        if isinstance(route, APIRoute) and any(
            (m, route.path) in DEPRECATED for m in route.methods or ()
        ):
            route.deprecated = True
