"""One private FreeIPA provider per fleet, selected at first setup."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel, Field

from opstend.adapters import freeipa
from opstend.config import DirectoryConfig, DirectoryMode
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "directory"
SETTINGS = "settings"
OBSERVATION = "observation"
INTERVAL = timedelta(minutes=1)
EXPIRES = 3 * INTERVAL


class ExternalConnection(BaseModel):
    hostname: str = Field(max_length=253, description="FreeIPA HTTPS hostname")
    address: str = Field(max_length=15, description="Private IPv4 address")
    ca_pem: str = Field(max_length=32768, description="FreeIPA CA certificate in PEM form")
    ca_sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="Independently verified CA SHA-256"
    )

    def config(self) -> DirectoryConfig:
        return DirectoryConfig(
            hostname=self.hostname,
            address=IPv4Address(self.address),
            ca_file="",
            ca_sha256=self.ca_sha256,
        )


async def connect_external(rt: Runtime, connection: ExternalConnection) -> None:
    config = connection.config()
    if rt.demo:
        freeipa.authority(connection.ca_pem, config.ca_sha256)
        result: dict[str, Any] = {"checks": {}}
    else:
        async with asyncio.timeout(25):
            result = await freeipa.FreeIPA(config, ca_pem=connection.ca_pem).observe()
    await rt.write({
        "op": "put", "kind": KIND, "id": SETTINGS,
        "data": {"mode": "own", "connection": connection.model_dump(), "verified": {
            "mode": "own", "binding": [config.hostname, str(config.address), config.ca_sha256],
            "observed_at": datetime.now(UTC).isoformat(),
            "state": "waiting" if rt.demo else "connected", "checks": result["checks"],
        }},
    })  # fmt: skip


def selected(rt: Runtime) -> str:
    default = "directory" if rt.config.directory is not None else "disabled"
    return str((rt.store.get(KIND, SETTINGS) or {}).get("mode", default))


async def select(rt: Runtime, mode: DirectoryMode) -> None:
    await rt.write({"op": "put", "kind": KIND, "id": SETTINGS, "data": {"mode": mode}})


def observation(rt: Runtime, age: timedelta) -> dict[str, Any] | None:
    settings = rt.store.get(KIND, SETTINGS) or {}
    connection = settings.get("connection")
    binding = (
        [connection["hostname"], connection["address"], connection["ca_sha256"]]
        if connection
        else None
    )
    candidates = (rt.store.get(KIND, OBSERVATION), settings.get("verified"))
    matching = [
        item
        for item in candidates
        if item and item["mode"] == selected(rt) and (binding is None or item["binding"] == binding)
    ]
    current = max(matching, key=lambda item: item["observed_at"], default=None)
    if current is None or datetime.now(UTC) - datetime.fromisoformat(current["observed_at"]) > age:
        return None
    return current


async def refresh(rt: Runtime) -> None:
    """The leader reads the selected provider and replicates a dated, redacted observation."""
    mode = selected(rt)
    saved = (rt.store.get(KIND, SETTINGS) or {}).get("connection")
    connection = ExternalConnection.model_validate(saved) if saved and mode == "own" else None
    config = connection.config() if connection else rt.config.directory
    if rt.demo or mode == "disabled" or config is None or not rt.store.list("user"):
        return
    prior = observation(rt, INTERVAL)
    binding = [config.hostname, str(config.address), config.ca_sha256]
    if prior and prior["binding"] == binding:
        return
    try:
        async with asyncio.timeout(25):
            result = await freeipa.FreeIPA(
                config, ca_pem=connection.ca_pem if connection else None
            ).observe()
        state = "connected"
    except (TimeoutError, httpx.HTTPError, OSError, ValueError, freeipa.Unavailable):
        state, result = "unavailable", {}
    await rt.write({
        "op": "put", "kind": KIND, "id": OBSERVATION,
        "data": {
            "mode": mode, "binding": binding,
            "observed_at": datetime.now(UTC).isoformat(),
            "state": state, "checks": result.get("checks", {}),
        },
    })  # fmt: skip


def overview(rt: Runtime) -> dict[str, Any]:
    mode = selected(rt)
    seen = observation(rt, EXPIRES)
    return {
        "mode": mode,
        "state": seen["state"] if seen else ("disabled" if mode == "disabled" else "waiting"),
        "hostname": seen["binding"][0] if seen else None,
        "web_url": f"https://{seen['binding'][0]}/ipa/ui/"
        if seen and seen["state"] == "connected"
        else None,
        "observed_at": seen["observed_at"] if seen else None,
        "checks": seen["checks"] if seen else {},
    }


def describe(rt: Runtime) -> tuple[str, str]:
    current = overview(rt)
    if current["state"] == "connected":
        return "external", tr("Private FreeIPA directory at {host}.", host=current["hostname"])
    if current["state"] == "unavailable":
        return "none", tr("FreeIPA at {host} could not be verified.", host=current["hostname"])
    if current["state"] == "waiting":
        return "none", tr("FreeIPA was selected. Waiting for a verified private connection.")
    return "none", tr("FreeIPA is turned off for this fleet.")
