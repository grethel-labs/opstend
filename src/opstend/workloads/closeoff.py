"""Closing an application off: no port of it is reachable any more, from anywhere.

For an application with a flaw that is known to be exploited and that the internet
reaches. Its containers keep running and its data stays; only what reached it from
outside is gone, until a person opens it again (the job can be rolled back).
"""

from __future__ import annotations

from typing import Any


def _key(port: dict[str, Any]) -> str:
    return f"{port.get('container')}/{port.get('protocol', 'tcp')}"


def close(doc: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Make every port internal; returns what each was, by service and port."""
    before: dict[str, dict[str, dict[str, Any]]] = {}
    for service in doc.get("services", []):
        for port in service.get("ports", []):
            kept = {"exposure": port.get("exposure", "internal")}
            if "hostname" in port:
                kept["hostname"] = port["hostname"]
                port["hostname"] = None
            before.setdefault(service["name"], {})[_key(port)] = kept
            port["exposure"] = "internal"
    if before and not doc.get("closed_off"):
        doc["closed_off"] = before  # kept, so that a person can open it again
    return before


def reopen(doc: dict[str, Any], before: dict[str, dict[str, dict[str, Any]]] | None = None) -> None:
    before = before if before is not None else doc.get("closed_off") or {}
    doc.pop("closed_off", None)
    for service in doc.get("services", []):
        for port in service.get("ports", []):
            kept = before.get(service["name"], {}).get(_key(port))
            if kept:
                port.update(kept)


def is_closed(doc: dict[str, Any]) -> bool:
    return all(
        port.get("exposure") == "internal"
        for service in doc.get("services", [])
        for port in service.get("ports", [])
    )
