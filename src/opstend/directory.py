"""One private FreeIPA provider per fleet, selected at first setup."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx

from opstend.adapters import freeipa
from opstend.config import DirectoryMode
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "directory"
SETTINGS = "settings"
OBSERVATION = "observation"
INTERVAL = timedelta(minutes=1)
EXPIRES = 3 * INTERVAL


def selected(rt: Runtime) -> str:
    default = "directory" if rt.config.directory is not None else "disabled"
    return str((rt.store.get(KIND, SETTINGS) or {}).get("mode", default))


async def select(rt: Runtime, mode: DirectoryMode) -> None:
    await rt.write({"op": "put", "kind": KIND, "id": SETTINGS, "data": {"mode": mode}})


def observation(rt: Runtime, age: timedelta) -> dict[str, Any] | None:
    current = rt.store.get(KIND, OBSERVATION)
    if current is None or current["mode"] != selected(rt):
        return None
    if datetime.now(UTC) - datetime.fromisoformat(current["observed_at"]) > age:
        return None
    return current


async def refresh(rt: Runtime) -> None:
    """The leader reads the selected provider and replicates a dated, redacted observation."""
    mode = selected(rt)
    config = rt.config.directory
    if rt.demo or mode == "disabled" or config is None or not rt.store.list("user"):
        return
    prior = observation(rt, INTERVAL)
    binding = [config.hostname, str(config.address), config.ca_sha256]
    if prior and prior["binding"] == binding:
        return
    try:
        async with asyncio.timeout(25):
            result = await freeipa.FreeIPA(config).observe()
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
