"""The model catalog: what can be run, where it comes from and how far it is verified.

Three lists, kept apart because they mean different things:

* **Shipped** (`curated`): the models of the table that ships with this release of
  OpsTend (`catalog/inference-models.json`). Pinned and checked by whoever released it.
  Always shown, also when no registry answers.
* **Discovered**: candidate revisions the AI engines found in the registries they were
  told to watch (setting `hub_catalog`, Hugging Face). Needs no OpsTend release. Each
  engine owns what is compatible and what passes admission; OpsTend only shows its state
  and passes on requests. A candidate becomes installable only after the engine verified
  every artifact of the set it names in quarantine (`admit`), and `install` refuses
  everything else, whatever the page sends.
* **Hosted**: the models the AI gateway lists for its subscriptions and cloud
  connections, with the gateway's own account of when that list was read and whether the
  account is known to have access. They run at the provider; nothing is downloaded or
  scanned here, and reading them never changes what Zorec uses.

Nothing here downloads a model. Talking to an engine uses its control API with the key
OpsTend gave it and the certificate authority OpsTend learned from it (`engines.known`).
"""

from __future__ import annotations

import re
import ssl
import time
from typing import TYPE_CHECKING, Any

import httpx

from opstend import model_service as ms
from opstend.i18n import tr
from opstend.workloads import engines
from opstend.workloads.models import Workload, WorkloadState
from opstend.zorec.providers import OpenAICompatible, ProviderError

if TYPE_CHECKING:
    from opstend.runtime import Runtime

REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}/[A-Za-z0-9][A-Za-z0-9_.-]{0,95}")
COMMIT = re.compile(r"[0-9a-f]{40}")
PATH = re.compile(r"[\w./+-]{1,255}")
# What of an engine's scan record is shown: who scanned with which rules, when, how much.
SCAN_KEYS = (
    "state", "scanner", "scanner_version", "rules_version", "rules_published_at",
    "scanned_at", "covered_bytes", "findings", "reason",
)  # fmt: skip
TIMEOUT = 15.0


def curated(rt: Runtime) -> list[dict[str, Any]]:
    """The models this release ships. Their pins were checked when the release was made."""
    release = (ms.adapter(rt, ms.DEFAULT_ADAPTER) or ms.Adapter.model_construct(version="")).version
    return [
        {
            "id": m["id"],
            "name": m.get("name") or m["id"],
            "origin": f"{m.get('repository', '')}@{str(m.get('revision', ''))[:12]}",
            "license": m.get("license"),
            "size": ms.model_bytes(m),
            "gpu": bool((m.get("needs") or {}).get("gpu")),
            "context": m.get("context"),
            "checked": m.get("checked"),
            "release": release,
        }
        for m in ms.table()
    ]


def _scan(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return {k: value[k] for k in SCAN_KEYS if k in value}


def _artifact(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "file": item.get("file"),
        "size_bytes": item.get("size_bytes"),
        "sha256": item.get("sha256"),
        "pin_state": item.get("pin_state"),
        "malware_scan": _scan(item.get("malware_scan")),
    }


def _verification(raw: Any) -> dict[str, Any] | None:
    """The engine's last admission check, reduced to what the page shows. Findings,
    pending checks, scanner errors and incomplete coverage stay separate states."""
    if not isinstance(raw, dict) or raw.get("state") in (None, "idle", "scanner_disabled"):
        return None
    return {
        "state": raw.get("state"),
        "repository": raw.get("repository"),
        "revision": raw.get("revision"),
        "files": [str(f) for f in raw.get("files") or []],
        "verified": raw.get("artifacts_verified") is True,
        "error": raw.get("error"),
        "artifacts": [
            {
                "sha256": a.get("sha256"),
                "size_bytes": a.get("size_bytes"),
                "state": a.get("state"),
                "reason": a.get("reason"),
                "origin": a.get("origin"),
                "malware_scan": _scan(a.get("malware_scan")),
            }
            for a in raw.get("artifacts") or []
            if isinstance(a, dict)
        ],
    }


def _admission(raw: dict[str, Any], mine: dict[str, Any] | None) -> str:
    """The engine's word on admission. An engine of an older release says `pending` for
    every candidate; its verification of this very revision is then what counts."""
    said = str(raw.get("admission") or "pending")
    if mine is None or said != "pending":
        return said
    if mine["state"] == "checking":
        return "checking"
    return "verified" if mine["verified"] and mine["state"] == "done" else "blocked"


def candidate(
    raw: dict[str, Any], engine: str, verification: dict[str, Any] | None
) -> dict[str, Any]:
    """One discovered candidate as the page shows it."""
    revision = raw.get("revision")
    same = (
        verification
        and revision
        and verification.get("revision") == revision
        and verification.get("repository") == raw.get("repository")
    )
    mine = verification if same else None
    return {
        "engine": engine,
        "registry": raw.get("registry"),
        "repository": raw.get("repository"),
        "reference": raw.get("reference"),
        "revision": revision,
        "publisher": raw.get("publisher"),
        "license": raw.get("license"),
        "checked_at": raw.get("checked_at"),
        "state": raw.get("state"),
        "error": raw.get("error"),
        "requirements": raw.get("requirements") or {},
        "admission": _admission(raw, mine),
        "admission_reason": raw.get("admission_reason"),
        "artifacts": [_artifact(a) for a in raw.get("artifacts") or [] if isinstance(a, dict)],
        "verification": mine,
        # OpsTend lets a person install once the engine verified the set (see `install`).
        "may_install": bool(mine and mine["verified"] and mine["state"] == "done"),
    }


def _client(rt: Runtime, w: Workload) -> tuple[httpx.AsyncClient, str, dict[str, str]]:
    address, _port, control = engines.listens(rt, w)
    if not address or control is None:
        raise RuntimeError(tr("{name} has no control interface.", name=w.name))
    have = engines.known(rt).get(w.id) or {}
    ca = str(have.get("ca_pem") or "")
    if not ca:
        raise RuntimeError(
            tr("OpsTend does not know yet which certificate to trust for {name}.", name=w.name)
        )
    context = ssl.create_default_context(cadata=ca)
    client = httpx.AsyncClient(timeout=TIMEOUT, transport=ms.transport, verify=context)
    return (
        client,
        f"https://{address}:{control}",
        {"Authorization": f"Bearer {ms.workload_key(rt, w.id)}"},
    )


async def call(
    rt: Runtime, w: Workload, method: str, path: str, body: Any = None
) -> tuple[int, Any]:
    client, base, headers = _client(rt, w)
    try:
        resp = await client.request(method, f"{base}{path}", headers=headers, json=body)
    except httpx.HTTPError as exc:
        raise RuntimeError(
            tr("{name} does not answer on its control interface: {reason}",
               name=w.name, reason=type(exc).__name__)
        ) from None  # fmt: skip
    finally:
        await client.aclose()
    try:
        data = resp.json()
    except ValueError:
        data = {}
    return resp.status_code, data


def _engine(rt: Runtime, engine_id: str) -> Workload:
    found = next((w for w in engines.every(rt) if w.id == engine_id), None)
    if found is None:
        raise LookupError(tr("There is no AI engine {id}.", id=engine_id))
    return found


async def engine_report(rt: Runtime, w: Workload) -> dict[str, Any]:
    """What one engine says about its registry candidates. An engine that does not run, or
    does not answer, is reported as such; it never makes the whole catalog fail."""
    host = rt.store.get("host", w.host_id or "") or {}
    out: dict[str, Any] = {
        "id": w.id,
        "name": ms.shown_name(w.name, w.adapter),
        "host_name": host.get("name", w.host_id),
        "state": "unreachable",
        "error": None,
        "approved": [
            x.strip() for x in str(w.settings.get("hub_catalog") or "").split(",") if x.strip()
        ],
        "candidates": [],
        "verification": None,
        "scanner_ready": False,
        "templates": [],
    }
    if w.state != WorkloadState.RUNNING:
        out["state"] = "stopped"
        return out
    try:
        status, data = await call(rt, w, "GET", "/control/v1/models")
    except RuntimeError as exc:
        out["error"] = str(exc)
        return out
    if status != 200 or not isinstance(data, dict):
        out["error"] = tr("The engine answered with code {code}.", code=status)
        return out
    verification = _verification(data.get("discovery_verification"))
    try:
        said, listed = await call(rt, w, "GET", "/control/v1/templates")
        names = [
            str(t.get("name")) for t in (listed or {}).get("templates", []) if isinstance(t, dict)
        ]
        out["templates"] = names if said == 200 else []
    except RuntimeError:
        pass
    raw = data.get("discovery_verification")
    out.update(
        state="ok",
        verification=verification,
        scanner_ready=isinstance(raw, dict) and raw.get("state") not in (None, "scanner_disabled"),
        candidates=[
            candidate(c, w.id, verification)
            for c in data.get("discovery") or []
            if isinstance(c, dict)
        ],
    )
    return out


async def hosted(rt: Runtime) -> list[dict[str, Any]]:
    """The models of each gateway OpsTend connected to Zorec, as the gateway lists them
    (`catalog_state`, `catalog_access`, `catalog_checked_at`). Only subscriptions and cloud
    connections; models that run in your network are the engines' business."""
    out = []
    for p in rt.ai.providers:
        if p.preset != ms.PRESET:
            continue
        item: dict[str, Any] = {"provider": p.id, "label": p.label, "models": [], "error": None}
        try:
            key = rt.vault.reveal(p.secret_id) if p.secret_id else None
            source = OpenAICompatible(p, key, ms.transport)
            try:
                listed = await source.catalog(scope="cloud")
            finally:
                await source.client.aclose()
        except (ProviderError, KeyError, RuntimeError) as exc:
            item["error"] = str(exc)
            out.append(item)
            continue
        item["models"] = [
            {
                "id": m.id,
                "class": m.cls,
                "backend": m.backend,
                # Never claim more than the gateway says: no state means it did not say.
                "state": m.catalog_state or "unknown",
                "access": m.catalog_access or "unconfirmed",
                "checked_at": m.catalog_checked_at,
                "selected": m.id == p.model,
            }
            for m in listed
            if m.cls in ("subscription", "cloud")
        ]
        # A model that left the list stays what Zorec uses; only the page says it is gone.
        item["selection"] = {
            "model": p.model,
            "listed": p.model in {m["id"] for m in item["models"]},
        }
        out.append(item)
    return out


async def build(rt: Runtime) -> dict[str, Any]:
    reports = [await engine_report(rt, w) for w in engines.every(rt)]
    return {
        "checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "shipped": curated(rt),
        "engines": reports,
        "hosted": await hosted(rt),
        # The shipped models stay offered whatever the registries do.
        "fallback": any(r["state"] == "unreachable" for r in reports)
        or any(c["state"] in ("stale", "unavailable") for r in reports for c in r["candidates"]),
    }


def _files(given: Any) -> list[str]:
    if not isinstance(given, list) or not 1 <= len(given) <= 16:
        raise ValueError(tr("Name between 1 and 16 files of the candidate."))
    names = [str(f) for f in given]
    if len(set(names)) != len(names) or not all(
        PATH.fullmatch(n) and ".." not in n.split("/") for n in names
    ):
        raise ValueError(tr("The file names are not valid or repeat."))
    return names


async def admit(
    rt: Runtime, engine_id: str, repository: str, revision: str, files: Any
) -> dict[str, Any]:
    """Ask the engine to verify the files of an immutable revision in quarantine."""
    if not REPOSITORY.fullmatch(repository) or not COMMIT.fullmatch(revision):
        raise ValueError(
            tr("Name a repository and its immutable revision (40 hexadecimal digits).")
        )
    names = _files(files)
    w = _engine(rt, engine_id)
    status, data = await call(
        rt, w, "POST", "/control/v1/admission",
        {"repository": repository, "revision": revision, "files": names},
    )  # fmt: skip
    if status != 202:
        raise RuntimeError(str((data or {}).get("error") or tr("The engine refused the request.")))
    return {"engine": engine_id, "state": "checking", "repository": repository, "revision": revision,
            "files": names}  # fmt: skip


async def refresh(rt: Runtime, engine_id: str) -> dict[str, Any]:
    """Ask an engine to read its registries now. An engine of an older release cannot: the
    answer says so, and its own schedule (every quarter of an hour) stays."""
    w = _engine(rt, engine_id)
    status, data = await call(rt, w, "POST", "/control/v1/discovery/refresh", {})
    if status == 202:
        return {"engine": engine_id, "state": "refreshing"}
    if status == 404:
        return {"engine": engine_id, "state": "unsupported"}
    raise RuntimeError(str((data or {}).get("error") or tr("The engine refused the request.")))


async def install(rt: Runtime, engine_id: str, body: dict[str, Any]) -> dict[str, Any]:
    """Add a discovered model to an engine. Refused unless the engine itself reports that
    every file of the set passed verification in quarantine for this very revision. The
    engine then pins, downloads what it does not have, checks and admits it again."""
    repository, revision = str(body.get("repository") or ""), str(body.get("revision") or "")
    path, template = str(body.get("file") or ""), str(body.get("template") or "")
    extra = body.get("artifacts") or []
    if (
        not REPOSITORY.fullmatch(repository)
        or not COMMIT.fullmatch(revision)
        or not PATH.fullmatch(path)
    ):
        raise ValueError(tr("Name a repository, its immutable revision and a file of it."))
    w = _engine(rt, engine_id)
    report = await engine_report(rt, w)
    if report["state"] != "ok":
        raise RuntimeError(report["error"] or tr("The engine does not run."))
    found = next(
        (c for c in report["candidates"]
         if c["repository"] == repository and c["revision"] == revision),
        None,
    )  # fmt: skip
    if found is None or not found["may_install"]:
        raise PermissionError(
            tr("This revision has not passed admission on the engine. Verify its files first.")
        )
    needed = [path, *(str(a.get("file")) for a in extra if isinstance(a, dict))]
    if not set(needed) <= set(found["verification"]["files"]):
        raise PermissionError(
            tr("Some of these files were not part of the verified set. Verify them first.")
        )
    payload = {k: v for k, v in body.items() if k not in ("engine",)}
    # The engine takes a model's context from the registry only when told: the longest
    # the model's own metadata names, and the engine's configured window within it.
    longest = int(payload.get("context_max") or found["requirements"].get("context_tokens") or 4096)
    wanted = int(w.settings.get("context") or payload.get("context") or 4096)
    payload.setdefault("context_max", longest)
    payload.setdefault("context", min(wanted, int(payload["context_max"])))
    payload.update(repository=repository, revision=revision, file=path, template=template)
    status, data = await call(rt, w, "POST", "/control/v1/models", payload)
    if status != 202:
        raise RuntimeError(str((data or {}).get("error") or tr("The engine refused the request.")))
    return {"engine": engine_id, **(data or {})}
