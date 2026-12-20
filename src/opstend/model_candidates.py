"""Model candidates an engine discovered, and whether it verified the files of one
(docs/design-model-candidates.md, "Interfaces").

The engine reads the approved Hugging Face repositories (its setting `hub_catalog`) and
verifies named files in quarantine. Everything here is what it answered, reduced to the
keys of the API. Names and licenses come from the registry: data, never instructions.
"""

from __future__ import annotations

from typing import Any

CANDIDATE = ("repository", "reference", "revision", "publisher", "license", "checked_at",
             "state", "error", "admission", "admission_reason")  # fmt: skip
ARTIFACT = ("file", "size_bytes", "sha256", "pin_state")
VERIFIED_FILE = ("sha256", "size_bytes", "state", "reason", "origin")
SCAN = ("state", "scanner", "scanner_version", "rules_version", "rules_published_at",
        "scanned_at", "covered_bytes", "findings", "reason")  # fmt: skip


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def _keys(value: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: value.get(k) for k in keys}


def _scan(value: Any) -> dict[str, Any]:
    return {k: v for k, v in _dict(value).items() if k in SCAN}


def _candidate(c: dict[str, Any]) -> dict[str, Any]:
    needs = _dict(c.get("requirements"))
    return _keys(c, CANDIDATE) | {
        "requirements": _keys(needs, ("architecture", "context_tokens")),
        "artifacts": [
            _keys(a, ARTIFACT) | {"malware_scan": _scan(a.get("malware_scan"))}
            for a in _dicts(c.get("artifacts"))
        ],
    }


def _verification(said: dict[str, Any]) -> dict[str, Any] | None:
    """The engine's one verification; None while it has none."""
    if said.get("state") not in ("checking", "done"):
        return None
    files = said.get("files")
    return _keys(said, ("state", "repository", "revision", "error")) | {
        "files": [str(f) for f in files] if isinstance(files, list) else [],
        "verified": said.get("artifacts_verified") is True,
        "artifacts": [
            _keys(a, VERIFIED_FILE) | {"malware_scan": _scan(a.get("malware_scan"))}
            for a in _dicts(said.get("artifacts"))
        ],
    }


def discovery(listed: dict[str, Any], approved: list[str]) -> dict[str, Any]:
    """`discovery` of one engine, from its `GET /control/v1/models`. An engine of a release
    without discovery says nothing: no scanner, no candidates."""
    said = _dict(listed.get("discovery_verification"))
    return {
        "approved": approved,
        "scanner_ready": said.get("state") in ("idle", "checking", "done"),
        "candidates": [_candidate(c) for c in _dicts(listed.get("discovery"))],
        "verification": _verification(said),
    }


def admission(
    engine_id: str, listed: dict[str, Any], entry: dict[str, Any]
) -> dict[str, Any] | None:
    """What proves that the engine verified every file `entry` pins, or None. Only a
    finished, passed verification of the entry's repository and revision counts."""
    found = _verification(_dict(listed.get("discovery_verification")))
    if (
        found is None
        or found["state"] != "done"
        or not found["verified"]
        or found["repository"] != entry.get("repository")
        or found["revision"] != entry.get("revision")
    ):
        return None
    passed = {a["sha256"]: a["malware_scan"] for a in found["artifacts"] if a["state"] == "passed"}
    pinned = [entry, entry.get("draft"), *(entry.get("artifacts") or [])]
    wanted = [f.get("sha256") for f in pinned if f]
    if not all(wanted) or not all(sha in passed for sha in wanted):
        return None
    scans = [passed[sha] for sha in wanted]
    return {
        "engine": engine_id,
        "repository": found["repository"],
        "revision": found["revision"],
        "rules_version": scans[0].get("rules_version"),
        # The oldest: a file verified before may carry its earlier evidence.
        "scanned_at": min((str(s.get("scanned_at") or "") for s in scans), default=""),
    }
