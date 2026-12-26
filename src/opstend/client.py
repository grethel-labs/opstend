"""A small client for the OpsTend HTTP API.

Used by `opstend apply`, and by a cluster that connects a freshly installed node.
It signs in with an API token or a user name and password, and trusts exactly the
certificate whose fingerprint the person confirmed (or the system's trust store).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from opstend.adapters.base import pinned_context
from opstend.config import DirectoryMode
from opstend.onboarding.scan import certificate_fingerprint


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


def normalize_fingerprint(value: str) -> str:
    return "".join(c for c in value.upper() if c in "0123456789ABCDEF")


async def fetch_certificate(url: str) -> tuple[str, str]:
    """(SHA-256 fingerprint, PEM) of the server at `url`."""
    parts = urlsplit(url)
    return await certificate_fingerprint(parts.hostname or "", parts.port or 443)


async def pinned_certificate(url: str, *fingerprints: str) -> str:
    """The server's certificate, if it is the one with one of these fingerprints."""
    seen, pem = await fetch_certificate(url)
    if normalize_fingerprint(seen) not in map(normalize_fingerprint, fingerprints):
        raise ApiError(495, f"the certificate fingerprint is {seen}, not the confirmed one")
    return pem


class Client:
    def __init__(
        self,
        url: str,
        *,
        cert_pem: str | None = None,
        token: str | None = None,
        language: str = "en",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"accept-language": language, "user-agent": "opstend-client"}
        if token:
            headers["authorization"] = f"Bearer {token}"
        self.http = httpx.AsyncClient(
            base_url=url.rstrip("/"),
            verify=pinned_context(cert_pem),
            headers=headers,
            timeout=60,
            transport=transport,
        )

    async def __aenter__(self) -> Client:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()

    async def request(self, method: str, path: str, body: Any = None) -> Any:
        response = await self.http.request(method, path, json=body)
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text
            raise ApiError(response.status_code, str(detail)[:600])
        return response.json() if response.content else None

    async def get(self, path: str) -> Any:
        return await self.request("GET", path)

    async def post(self, path: str, body: Any = None) -> Any:
        return await self.request("POST", path, body if body is not None else {})

    async def session(self) -> dict[str, Any]:
        data: dict[str, Any] = await self.get("/api/session")
        if data.get("csrf"):
            self.http.headers["x-csrf-token"] = data["csrf"]
        return data

    async def login(self, username: str, password: str) -> dict[str, Any]:
        data: dict[str, Any] = await self.post(
            "/api/session", {"username": username, "password": password}
        )
        self.http.headers["x-csrf-token"] = data["csrf"]
        return data

    async def create_first_admin(
        self, username: str, password: str, code: str, *, directory: DirectoryMode = "directory"
    ) -> None:
        data = await self.post(
            "/api/setup",
            {"username": username, "password": password, "code": code, "directory": directory},
        )
        self.http.headers["x-csrf-token"] = data["csrf"]

    async def wait_task(self, task: dict[str, Any], seconds: float = 1800) -> dict[str, Any]:
        """Follow an onboarding task to its end; raise with the failed step's reason."""
        end = time.monotonic() + seconds
        while task["state"] == "running":
            if time.monotonic() > end:
                raise ApiError(504, f"{task['title']}: still running")
            await asyncio.sleep(1)
            task = await self.get(f"/api/onboarding/tasks/{task['id']}")
        if task["state"] != "done":
            failed = next((s for s in task.get("steps", []) if s["state"] == "failed"), None)
            reason = (failed or {}).get("detail") or task.get("error") or task["state"]
            raise ApiError(409, f"{task['title']}: {reason}")
        return task

    async def run_job(self, job: dict[str, Any], seconds: float = 3600) -> dict[str, Any]:
        """Approve a previewed job and wait until it is verified."""
        if job["state"] in ("previewed", "awaiting_approval"):
            await self.post(f"/api/jobs/{job['id']}/approve", {"fingerprint": job["fingerprint"]})
        end = time.monotonic() + seconds
        while True:
            current: dict[str, Any] = (await self.get(f"/api/jobs/{job['id']}"))["job"]
            if current["state"] in ("succeeded", "failed", "rolled_back", "rejected", "cancelled"):
                break
            if time.monotonic() > end:
                raise ApiError(504, f"{job['title']}: still running")
            await asyncio.sleep(1)
        if current["state"] != "succeeded":
            errors = "; ".join(s.get("error") or "" for s in current.get("steps", []))
            raise ApiError(409, f"{job['title']}: {current['state']} {errors}".strip())
        return current
