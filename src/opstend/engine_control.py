"""OpsTend as a client of an engine's control API (grethel-labs/inference).

The engine listens with its own certificate on its control port (`INFERENCE_CONTROL_PORT`)
and takes the key OpsTend generated for it (`api_key`). The contract
(docs/design-model-table.md, "Interfaces"):

    GET    /control/v1/models          the models it knows, `active {id, profile}`, and per
                                       model `downloaded`, `profiles` and `fits` per profile
    POST   /control/v1/models          {"entry": {...}}: pin, download and check one entry;
                                       202, or 409 (pins differ from the Hub), 507 (disk),
                                       422 (fits no profile). Unloads nothing.
    POST   /control/v1/active          {"id", "profile"}: unload the model it runs, then
                                       load this one; 200 once it answers
    DELETE /control/v1/models/{id}     delete a model's files; 409 for the active one
    POST   /control/v1/discovery/refresh  read the approved repositories again (202)
    POST   /control/v1/admission       {"repository", "revision", "files"}: verify these
                                       files in quarantine (202); one verification at a time

The jobs of `opstend.model_replace` change models; the model table's page also asks for a
refresh and a verification (docs/design-model-candidates.md). The key never leaves this
module.
"""

from __future__ import annotations

import hashlib
import json
import ssl
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from opstend import i18n
from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTIVATE_TIMEOUT = 900.0  # seconds a load of a large model may take, the unload included


class ControlError(RuntimeError):
    """The engine refused or failed; `status` is its HTTP status (0: not reached)."""

    def __init__(self, status: int, body: dict[str, Any], text: str) -> None:
        super().__init__(text)
        self.status = status
        self.body = body


@dataclass
class Control:
    url: str  # https://<address>:<control port>
    key: str
    ca_pem: str
    transport: httpx.AsyncBaseTransport | None = None

    def _client(self, timeout: float) -> httpx.AsyncClient:
        if self.transport is not None:
            return httpx.AsyncClient(transport=self.transport, timeout=timeout)
        context = ssl.create_default_context(cadata=self.ca_pem)
        return httpx.AsyncClient(verify=context, timeout=timeout, trust_env=False)

    async def _call(
        self, method: str, path: str, body: Any = None, timeout: float = 30.0
    ) -> dict[str, Any]:
        headers = {"authorization": f"Bearer {self.key}"}
        try:
            async with self._client(timeout) as client:
                answer = await client.request(method, self.url + path, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ControlError(
                0,
                {},
                tr("The engine's control API did not answer: {reason}", reason=i18n.said(exc, 200)),
            ) from None
        try:
            data = answer.json()
        except ValueError:
            data = {}
        data = data if isinstance(data, dict) else {"value": data}
        if answer.status_code >= 400:
            said = str(data.get("error") or answer.text[:300])
            stage = str(data.get("stage") or "")
            raise ControlError(
                answer.status_code,
                data,
                tr(
                    "The engine refused ({status}{stage}): {reason}",
                    status=answer.status_code,
                    stage=f", {stage}" if stage else "",
                    reason=said[:300],
                ),
            )
        return data

    async def models(self) -> dict[str, Any]:
        return await self._call("GET", "/control/v1/models")

    async def add(self, entry: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/control/v1/models", {"entry": entry}, timeout=120.0)

    async def activate(
        self, model_id: str, profile: str, timeout: float = ACTIVATE_TIMEOUT
    ) -> dict[str, Any]:
        return await self._call(
            "POST", "/control/v1/active", {"id": model_id, "profile": profile}, timeout=timeout
        )

    async def refresh_discovery(self) -> dict[str, Any]:
        return await self._call("POST", "/control/v1/discovery/refresh")

    async def admit(self, repository: str, revision: str, files: list[str]) -> dict[str, Any]:
        body = {"repository": repository, "revision": revision, "files": files}
        return await self._call("POST", "/control/v1/admission", body)

    async def delete(self, model_id: str) -> dict[str, Any]:
        return await self._call("DELETE", f"/control/v1/models/{model_id}", timeout=120.0)


def model_of(listed: dict[str, Any], model_id: str) -> dict[str, Any] | None:
    return next((m for m in listed.get("models") or [] if m.get("id") == model_id), None)


def active_of(listed: dict[str, Any]) -> tuple[str, str]:
    """(id, profile) the engine runs; ("", "") when it says none."""
    found = listed.get("active") or {}
    return str(found.get("id") or ""), str(found.get("profile") or "")


# Not part of the digest: what the engine adds or keeps for itself.
UNHASHED = ("checked", "needs", "note")


def entry_sha256(entry: dict[str, Any]) -> str:
    """The engine's digest of an entry (its docs/interfaces.md): canonical JSON without
    `checked`, `needs` and `note`, UTF-8, SHA-256."""
    kept = {k: v for k, v in entry.items() if k not in UNHASHED}
    text = json.dumps(kept, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def runs_other_entry(listed: dict[str, Any], wanted: dict[str, Any]) -> bool:
    """Whether the engine runs `wanted`'s model with another entry than `wanted` (options
    a release changed since): it stores and runs entries by digest. An engine that names
    no digest (before inference 1.10) never counts as changed."""
    found = listed.get("active") or {}
    if found.get("id") != wanted.get("id") or "entry_sha256" not in found:
        return False
    if found.get("entry_changed"):
        return True
    return found.get("entry_sha256") != entry_sha256(wanted)


def control_for(rt: Runtime, workload_id: str) -> Control:
    """The control API of one engine of the fleet, with the key OpsTend holds for it."""
    from opstend import model_service as ms
    from opstend.workloads import engines
    from opstend.workloads.models import Workload

    doc = rt.store.get("workload", workload_id)
    if doc is None:
        raise ControlError(0, {}, tr("The application {id} no longer exists.", id=workload_id))
    w = Workload.model_validate(doc)
    address, _, port = engines.listens(rt, w)
    if not address or not port:
        raise ControlError(0, {}, tr("{name} has no control port that OpsTend knows.", name=w.name))
    ca_pem = str((engines.known(rt).get(w.id) or {}).get("ca_pem") or "")
    if not ca_pem and ms.transport is None:
        raise ControlError(
            0, {}, tr("{name} has no action that says which certificate to trust.", name=w.name)
        )
    return Control(f"https://{address}:{port}", ms.workload_key(rt, w.id), ca_pem, ms.transport)
