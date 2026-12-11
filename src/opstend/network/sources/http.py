"""What the sources that speak HTTPS share: a client trusting exactly the pinned
certificate, and errors as `Problem`s."""

from __future__ import annotations

from typing import Any

import httpx

from opstend.adapters.base import pinned_context
from opstend.network.sources import Problem, SourceError


def client(
    url: str,
    cert_pem: str | None,
    *,
    auth: httpx.Auth | tuple[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 20.0,
    legacy_self_signed: bool = False,
) -> httpx.AsyncClient:
    """`cert_pem` given: only that certificate (or the CA that issued it) is trusted;
    plain `http://` only where a person chose it."""
    return httpx.AsyncClient(
        base_url=url.rstrip("/"),
        verify=pinned_context(cert_pem, legacy_self_signed=legacy_self_signed),
        auth=auth,
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
    )


def check(resp: httpx.Response) -> Any:
    """The JSON of a successful answer; a `SourceError` otherwise."""
    if resp.status_code == 401:
        raise SourceError(Problem.SIGN_IN, f"{resp.request.url.path}: 401")
    if resp.status_code == 403:
        raise SourceError(Problem.PERMISSION, f"{resp.request.url.path}: 403")
    if resp.status_code >= 400:
        raise SourceError(Problem.ANSWER, f"{resp.request.url.path}: {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise SourceError(Problem.ANSWER, f"{resp.request.url.path}: not JSON") from exc
