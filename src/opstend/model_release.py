"""The model table of the engine release that is coming (#655).

An engine release may change the options of a model. OpsTend's own table only comes with
an OpsTend release, so an engine could get ahead of it. Every release of the model service
therefore ships its table (`models-table.json`), and OpsTend takes it from there: the
leader fetches it for each engine version that runs or is offered, checks it and keeps it
in the replicated store. It goes into the live table once an engine runs that version
(`model_table.import_suggested`), never before.

What is checked: `SHA256SUMS` is signed by the release workflow of the model service
(Sigstore), lists files named after exactly this version, so an older release cannot be
served under a newer number, and gives the digest of the table; the table has a bounded
size and the form OpsTend knows. A table that fails is missing, never half taken.

While a version's table is missing, the update is not installed by itself, and every
place that says so names the reason (`waiting`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import TYPE_CHECKING, Any

import httpx
import yaml

from opstend import model_table
from opstend.i18n import tr
from opstend.workloads.catalog import CATALOG_DIR
from opstend.workloads.registry import image_parts

if TYPE_CHECKING:
    from opstend.runtime import Runtime

log = logging.getLogger("opstend.model_release")

REPOSITORY = "grethel-labs/inference"
IMAGES = ("grethel-labs/inference", "grethel-labs/inference-gateway")
IDENTITY = f"https://github.com/{REPOSITORY}/.github/workflows/release.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"
TABLE = "models-table.json"
KEPT = "model-table.releases"  # store meta: {version: the entries of its table}
FAILED = "model-table.failed"  # store meta: {version: {why, at, tries}}
LARGEST = 256 * 1024  # bytes of a file of a release that is read
MOST = 200  # entries of a table
FIRST_PAUSE, LONGEST_PAUSE = timedelta(minutes=10), timedelta(hours=6)
VERSION = re.compile(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})")

transport: httpx.AsyncBaseTransport | None = None  # tests answer for GitHub


class Missing(Exception):
    """Why a release's table cannot be taken: `why` is a key of `_REASONS`."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why


# -- versions ----------------------------------------------------------------------------


def number(version: str) -> tuple[int, int, int]:
    found = VERSION.fullmatch(version)
    return (int(found[1]), int(found[2]), int(found[3])) if found else (0, 0, 0)


def engine_version(image: str) -> str | None:
    """The release an image of the model service is, by its tag, or None for another image."""
    registry, repository, suffix = image_parts(image)
    if registry != "ghcr.io" or repository not in IMAGES:
        return None
    tag = suffix.partition("@")[0].removeprefix(":").removesuffix("-vulkan")
    return tag if VERSION.fullmatch(tag) else None


def newest(images: Iterable[str]) -> str | None:
    """The newest engine release among these images."""
    found = [v for image in images if (v := engine_version(image))]
    return max(found, key=number) if found else None


@cache
def shipped() -> str:
    """The engine release OpsTend ships, whose table its own covers."""
    adapter = yaml.safe_load((CATALOG_DIR / "inference-engine.yaml").read_text())
    return str(adapter["version"])


def _meta(store: Any, key: str) -> dict[str, Any]:
    return dict(json.loads((store.meta(key) if store is not None else None) or "{}"))


def kept(store: Any) -> dict[str, list[dict[str, Any]]]:
    return _meta(store, KEPT)


def covered(store: Any, version: str) -> bool:
    """Whether OpsTend has the model table of this engine release."""
    return number(version) <= number(shipped()) or version in kept(store)


def ahead(store: Any, images: Iterable[str]) -> bool:
    """Whether an engine of these images is newer than the release the live table's
    options are of: what differs is then the engine's news, not OpsTend's to undo."""
    version = newest(images)
    return version is not None and number(version) > number(model_table.table_version(store))


# -- what waits for a table --------------------------------------------------------------

_REASONS = {
    "": lambda v: tr(
        "OpsTend has not fetched the model table of inference {version} yet. It does so "
        "by itself within a few minutes.",
        version=v,
    ),
    "unreachable": lambda v: tr(
        "OpsTend could not fetch the model table of inference {version}: github.com did "
        "not answer as expected. It tries again by itself.",
        version=v,
    ),
    "none": lambda v: tr(
        "The release of inference {version} has no signed model table. OpsTend looks "
        "again by itself.",
        version=v,
    ),
    "signature": lambda v: tr(
        "The model table of inference {version} is not signed by its release, so OpsTend "
        "does not take it. It tries again by itself.",
        version=v,
    ),
    "form": lambda v: tr(
        "This version of OpsTend does not understand the model table of inference "
        "{version}. Update OpsTend.",
        version=v,
    ),
}


def waiting(images: Iterable[str]) -> str:
    """Why an update to these images waits for its model table, or "". Reads the store
    the model table is bound to."""
    store = model_table.bound()
    version = newest(images)
    if version is None or store is None or covered(store, version):
        return ""
    why = str((_meta(store, FAILED).get(version) or {}).get("why") or "")
    return _REASONS.get(why, _REASONS[""])(version)


def held(images: Iterable[str]) -> str:
    """The sentence of an update that is not installed by itself, or ""."""
    why = waiting(images)
    if not why:
        return ""
    return tr(
        "{why} Until then this update is not installed by itself, because the engine "
        "would run with options OpsTend does not know. You can install it yourself on the "
        "application's page under Versions.",
        why=why,
    )


def noted(images: Iterable[str], preview: str) -> str:
    """The preview of an update somebody installs, with what OpsTend does not know yet."""
    why = waiting(images)
    if not why:
        return preview
    return tr(
        "{preview}. Note: {why} Until OpsTend has it, the engine's own options of its "
        "models can differ from what OpsTend shows.",
        preview=preview,
        why=why,
    )


# -- fetching ----------------------------------------------------------------------------


def verify(data: bytes, bundle: bytes) -> None:
    """Verify with Sigstore against the release workflow of the model service."""
    from sigstore.models import Bundle
    from sigstore.verify import Verifier, policy

    Verifier.production().verify_artifact(
        data, Bundle.from_json(bundle), policy.Identity(identity=IDENTITY, issuer=ISSUER)
    )


async def _file(client: httpx.AsyncClient, version: str, name: str) -> bytes:
    url = f"https://github.com/{REPOSITORY}/releases/download/v{version}/{name}"
    body = bytearray()
    try:
        async with client.stream("GET", url) as response:
            if response.status_code == 404:
                raise Missing("none")
            if response.status_code != 200:
                raise Missing("unreachable")
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > LARGEST:
                    raise Missing("form")
    except httpx.HTTPError as exc:
        raise Missing("unreachable") from exc
    return bytes(body)


def read_table(data: bytes) -> list[dict[str, Any]]:
    """The entries of a release's table, or `Missing` when its form is not the known one."""
    try:
        table = json.loads(data)
        models = table["models"]
        if table["schema"] != 1 or not isinstance(models, list) or not 0 < len(models) <= MOST:
            raise Missing("form")
        for model in models:
            model_table.check_entry(model, from_release=True)
        if len({m["id"] for m in models}) != len(models):
            raise Missing("form")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise Missing("form") from exc
    return list(models)


async def fetch(version: str) -> list[dict[str, Any]]:
    """The checked table of one release, or `Missing`."""
    async with httpx.AsyncClient(
        transport=transport, timeout=30.0, follow_redirects=True
    ) as client:
        sums = await _file(client, version, "SHA256SUMS")
        bundle = await _file(client, version, "SHA256SUMS.sigstore.json")
        table = await _file(client, version, TABLE)
    try:
        await asyncio.to_thread(verify, sums, bundle)
    except Exception as exc:  # a bad bundle raises many kinds of errors
        log.warning("model table of %s: %s", version, type(exc).__name__)
        raise Missing("signature") from exc
    listed = {
        parts[1]: parts[0]
        for line in sums.decode(errors="replace").splitlines()
        if len(parts := line.split()) == 2
    }
    # The file names are what binds the signed list to this version. Should the model
    # service rename this one, every table counts as not signed until OpsTend follows.
    if f"inference-{version}-cpu-amd64.cdx.json" not in listed:
        raise Missing("signature")
    if listed.get(TABLE) != hashlib.sha256(table).hexdigest():
        raise Missing("signature")
    return read_table(table)


# -- on the leader -----------------------------------------------------------------------


def running(store: Any) -> set[str]:
    """The engine releases applications in operation run."""
    return {
        version
        for w in store.list("workload")
        if w.get("environment", "production") == "production"
        for service in w.get("services") or []
        if (version := engine_version(str(service.get("image") or "")))
    }


def offered(rt: Runtime) -> set[str]:
    """The engine releases offered to them: newer images, and newer adapters."""
    images = [
        str(i.get("candidate") or "")
        for doc in rt.store.list("app_update")
        for i in doc.get("items") or []
    ]
    images += [
        str(image) for u in rt.adapter_updates() for image in (u["offer"].images or {}).values()
    ]
    return {v for image in images if (v := engine_version(image))}


def _due(failed: dict[str, Any] | None, now: datetime) -> bool:
    if not failed:
        return True
    pause = min(FIRST_PAUSE * 2 ** min(failed["tries"] - 1, 10), LONGEST_PAUSE)
    return now >= datetime.fromisoformat(failed["at"]) + pause


async def sync(rt: Runtime) -> None:
    """Fetch the tables that are needed and not kept yet, and drop the ones that are not:
    also those OpsTend's own table covers by now."""
    needed = running(rt.store) | offered(rt)
    for version in sorted(needed, key=number):
        now = datetime.now(UTC)
        if covered(rt.store, version) or not _due(_meta(rt.store, FAILED).get(version), now):
            continue
        try:
            models = await fetch(version)
        except Missing as exc:
            failed = _meta(rt.store, FAILED)
            tries = int((failed.get(version) or {}).get("tries", 0)) + 1
            failed[version] = {"why": exc.why, "at": now.isoformat(), "tries": tries}
            await rt.write({"op": "meta", "key": FAILED, "value": json.dumps(failed)})
            continue
        found = kept(rt.store) | {version: models}
        await rt.write({"op": "meta", "key": KEPT, "value": json.dumps(found)})
    for key in (KEPT, FAILED):
        found = _meta(rt.store, key)
        # A version that is kept has not failed any more.
        done = kept(rt.store) if key == FAILED else {}
        own = number(shipped())
        if stale := [v for v in found if v not in needed or v in done or number(v) <= own]:
            for version in stale:
                del found[version]
            await rt.write({"op": "meta", "key": key, "value": json.dumps(found)})
