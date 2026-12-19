"""The model table of the live instance: which local models engines can load.

The table belongs to OpsTend's replicated store, not to a release (docs/model-service.md,
"The model table"). Each entry is a store document of kind `model_table`, in the schema of
the model service's own table (`models/table.json` of grethel-labs/inference) plus three
fields of OpsTend's:

* `profiles`: how fast against how long, `fast` (the MTP draft head, 262,144 tokens) and
  `long` (no draft, up to the model's most);
* `origin`: `suggested` (from the table a release ships, `catalog/inference-models.json`)
  or `added` (by a person or Zorec, through the engine's checks), with who and when;
* `checks`: what the engine found when it downloaded the files.

The release's entries are imported as suggestions when they are new or changed
(`import_suggested`); an entry is never removed by an import, so a model in use stays
choosable after a later release drops it. An entry made by hand passes `check_entry`
before it is stored and the engine's own checks before it is offered.

A process holds one store; `bind` is called by the runtime, so that the functions that
size and offer models read the live table without being handed the store.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opstend.i18n import tr

if TYPE_CHECKING:
    from opstend.runtime import Runtime

KIND = "model_table"
IMPORTED = "model-table.imported"  # store meta: sha256 of the release table last imported
RELEASE = Path(__file__).parent / "catalog" / "inference-models.json"
FAST, LONG = "fast", "long"
PROFILES: dict[str, dict[str, Any]] = {
    FAST: {"context": 262144, "draft": True},
    LONG: {"context": 1048576, "draft": False},
}
ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
REVISION = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/+-]{0,250}")
QUANT = re.compile(r"(?:UD-)?(?:I?Q[0-9]_[A-Z0-9_]+|Q[0-9]_[0-9]|BF16|F16|F32)", re.IGNORECASE)

_store: Any = None


def bind(store: Any) -> None:
    """The store the functions without one read (the runtime's)."""
    global _store
    _store = store


def release() -> list[dict[str, Any]]:
    return list(json.loads(RELEASE.read_text())["models"])


def templates() -> frozenset[str]:
    """The reviewed chat templates: those the release's entries use."""
    return frozenset(str(m["template"]) for m in release())


def entries(store: Any = None) -> list[dict[str, Any]]:
    """The live table by id; the release's own while the store has none yet."""
    store = store if store is not None else _store
    found = store.list(KIND) if store is not None else []
    return sorted(found, key=lambda m: m["id"]) if found else release()


def get(model_id: str, store: Any = None) -> dict[str, Any] | None:
    return next((m for m in entries(store) if m["id"] == model_id), None)


def ids(store: Any = None) -> list[str]:
    return [m["id"] for m in entries(store)]


def profiles(entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The entry's profiles; the default ones, capped at what the model can take. A model
    without a draft head has only `long` worth, but `fast` stays (without a draft)."""
    most = int(entry.get("context_max") or entry.get("context") or 4096)
    given = entry.get("profiles") or PROFILES
    out = {}
    for name, value in given.items():
        context = min(int(value.get("context") or most), most)
        out[str(name)] = {
            "context": context,
            "draft": bool(value.get("draft")) and bool(entry.get("draft")),
        }
    return out


def profile(entry: dict[str, Any], name: str) -> dict[str, Any]:
    found = profiles(entry).get(name)
    if found is None:
        raise ValueError(
            tr("The model {model} has no profile {profile}.", model=entry.get("id"), profile=name)
        )
    return found


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _same(a: dict[str, Any], b: dict[str, Any]) -> bool:
    keep = ("origin", "checks", "profiles")
    return {k: v for k, v in a.items() if k not in keep} == {
        k: v for k, v in b.items() if k not in keep
    }


def suggested(store: Any, version: str) -> list[dict[str, Any]]:
    """The documents an import writes: release entries that are new, or suggested ones the
    release changed. An entry added by hand is never overwritten."""
    out = []
    for raw in release():
        have = store.get(KIND, raw["id"])
        if have is not None and (
            (have.get("origin") or {}).get("kind") != "suggested" or _same(have, raw)
        ):
            continue
        doc = {**copy.deepcopy(raw), "origin": {"kind": "suggested", "release": version}}
        doc["profiles"] = (have or {}).get("profiles") or copy.deepcopy(PROFILES)
        if have and have.get("checks"):
            doc["checks"] = have["checks"]
        out.append(doc)
    return out


async def import_suggested(rt: Runtime) -> int:
    """Bring the release's entries into the live table, once per release table."""
    digest = _sha(RELEASE)
    if rt.store.meta(IMPORTED) == digest:
        return 0
    from opstend.model_service import DEFAULT_ADAPTER, adapter

    found = adapter(rt, DEFAULT_ADAPTER)
    docs = suggested(rt.store, found.version if found else "")
    for doc in docs:
        await rt.write({"op": "put", "kind": KIND, "id": doc["id"], "data": doc})
    await rt.write({"op": "meta", "key": IMPORTED, "value": digest})
    return len(docs)


def _file(item: Any, what: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError(
            tr(
                "{what}: a file with repository, revision, file, size and SHA-256 is needed.",
                what=what,
            )
        )
    if not REPOSITORY.fullmatch(str(item.get("repository") or "")):
        raise ValueError(
            tr("{what}: the repository must be OWNER/NAME of Hugging Face.", what=what)
        )
    if not REVISION.fullmatch(str(item.get("revision") or "")):
        raise ValueError(
            tr("{what}: the revision must be a full commit id (40 hex digits).", what=what)
        )
    name = str(item.get("file") or "")
    if not FILE.fullmatch(name) or ".." in name or not name.endswith((".gguf", ".gguf_file")):
        raise ValueError(tr("{what}: the file must be a GGUF file of the repository.", what=what))
    if not SHA256.fullmatch(str(item.get("sha256") or "")):
        raise ValueError(tr("{what}: the SHA-256 must be 64 hex digits.", what=what))
    size = item.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError(tr("{what}: the size in bytes is needed.", what=what))
    return item


def check_entry(raw: dict[str, Any]) -> dict[str, Any]:
    """An entry as the store keeps it, or why not. The engine checks the files again
    (pins against the Hub, structure, template) before it offers the model."""
    entry = copy.deepcopy(raw)
    if not ID.fullmatch(str(entry.get("id") or "")):
        raise ValueError(
            tr("The model id may hold lowercase letters, digits, dots, dashes and underscores.")
        )
    _file(entry, tr("The model"))
    if entry.get("draft") is not None:
        _file(entry["draft"], tr("The draft head"))
    for artifact in entry.get("artifacts") or []:
        _file(artifact, tr("A file the model needs"))
    if str(entry.get("template") or "") not in templates():
        raise ValueError(
            tr(
                "The chat template must be one of the reviewed ones: {names}.",
                names=", ".join(sorted(templates())),
            )
        )
    entry.setdefault("name", entry["id"])
    entry.setdefault("purpose", "chat")
    entry.setdefault("license", "")
    entry.setdefault("tools", True)
    entry.setdefault("needs", {"memory_mb": 0, "gpu": True})
    entry.setdefault("context", 32768)
    entry.setdefault("context_max", entry["context"])
    entry.setdefault("options", {})
    entry["profiles"] = profiles(entry)
    return entry


def quantization(file: str) -> str:
    """The quantization a GGUF file's name says, e.g. Q4_K_M; "" when it says none."""
    stem = file.rsplit("/", 1)[-1].removesuffix(".gguf")
    found = [m.group(0) for m in QUANT.finditer(stem)]
    return found[-1].upper() if found else ""


def added(entry: dict[str, Any], by: str, checks: dict[str, Any] | None = None) -> dict[str, Any]:
    """The document of an entry a person or Zorec added."""
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {**entry, "origin": {"kind": "added", "by": by, "at": when}, "checks": checks or {}}
