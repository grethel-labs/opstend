"""A pinned, read-only FreeIPA JSON-RPC connection for an OpsTend fleet."""

from __future__ import annotations

import hashlib
import ssl
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from opstend.config import DirectoryConfig, read_secret

READS = ("user_find", "group_find", "dnszone_find", "host_find", "cert_find")


class Unavailable(RuntimeError):
    """The endpoint did not confirm the requested state."""


def authority(pem: str, expected: str) -> ssl.SSLContext:
    if (
        pem.count("-----BEGIN CERTIFICATE-----") != 1
        or pem.count("-----END CERTIFICATE-----") != 1
        or hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest() != expected
    ):
        raise Unavailable
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_verify_locations(cadata=pem)
    return context


class FreeIPA:
    def __init__(
        self,
        config: DirectoryConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        ca_pem: str | None = None,
    ) -> None:
        self.config = config
        self.transport = transport
        self.ca_pem = ca_pem
        self.origin = f"https://{config.hostname}"
        self.peer = f"https://{config.address}"

    async def observe(self) -> dict[str, Any]:
        """Verify the private IP, TLS hostname, and CA; read bounded inventory if delegated."""
        config = self.config
        pem = self.ca_pem
        if pem is None:
            with Path(config.ca_file).open(encoding="ascii") as source:
                pem = source.read(32769)
        context = authority(pem, config.ca_sha256)
        async with httpx.AsyncClient(
            base_url=self.peer,
            headers={"Host": config.hostname, "Referer": f"{self.origin}/ipa"},
            verify=context,
            transport=self.transport,
            timeout=5,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = await self._request(client, "GET", "/ipa/config/ca.crt")
            authority(response.text, config.ca_sha256)
            if config.username is None:
                return {"checks": {}}
            password = read_secret(config.password_file)
            if not password:
                raise Unavailable
            await self._request(
                client, "POST", "/ipa/session/login_password",
                data={"user": config.username, "password": password},
            )  # fmt: skip
            try:
                checks: dict[str, int | None] = {}
                for method in READS:
                    checks[method] = await self._count(client, method)
                return {"checks": checks}
            finally:
                with suppress(httpx.HTTPError):
                    await self._rpc(client, "session_logout", {})

    async def _request(
        self, client: httpx.AsyncClient, verb: str, path: str, **kwargs: Any
    ) -> httpx.Response:
        if path == "/ipa/session/login_password":
            kwargs.setdefault("headers", {"Accept": "text/plain"})
        response = await client.request(
            verb, path, extensions={"sni_hostname": self.config.hostname}, **kwargs
        )
        response.raise_for_status()
        return response

    async def _rpc(
        self, client: httpx.AsyncClient, method: str, options: dict[str, Any]
    ) -> httpx.Response:
        return await self._request(
            client,
            "POST",
            "/ipa/session/json",
            headers={"Accept": "application/json"},
            json={"method": method, "params": [[], options], "id": 0},
        )

    async def _count(self, client: httpx.AsyncClient, method: str) -> int | None:
        # Keep each query bounded. A truncated or unauthorized result supplies no count.
        response = await self._rpc(client, method, {"sizelimit": 1000, "pkey_only": True})
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            return None
        result = data.get("result")
        if not isinstance(result, dict) or result.get("truncated") is not False:
            return None
        count = result.get("count")
        return count if type(count) is int and 0 <= count <= 1000 else None
