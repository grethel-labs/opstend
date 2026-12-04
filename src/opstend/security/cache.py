"""What the built-in lookup keeps between runs, so that it asks the public services
for as little as possible.

* OSV entries by id, valid as long as osv.dev reports the same `modified` time.
* The CISA KEV catalog with its ETag, for conditional requests.
* EPSS scores per CVE, for a day.

One JSON file in the node's data directory, on the node that scans (the leader). It is
not replicated: it holds nothing that cannot be downloaded again, and megabytes of it
have no place in the cluster's log. Entries nobody used for two weeks are dropped. The
demo and tests keep it in memory only.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("opstend.security")

UNUSED_AFTER = 14 * 86400.0
MAX_ENTRIES = 60_000
VERSION = 2  # 2: entries keep their upstream ids


class Cache:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.data: dict[str, Any] = {"version": VERSION, "osv": {}, "kev": None, "epss": {}}
        self.changed = False
        self.hits = 0
        self.misses = 0
        if path is not None:
            try:
                kept = json.loads(path.read_text())
                if isinstance(kept, dict) and kept.get("version") == VERSION:
                    self.data.update({k: kept[k] for k in ("osv", "kev", "epss") if k in kept})
            except (OSError, ValueError):
                pass  # no cache yet, or an unreadable one: start empty

    # -- OSV entries -----------------------------------------------------

    def vuln(self, vuln_id: str, modified: str) -> dict[str, Any] | None:
        """The kept entry, if osv.dev still reports the same `modified` time for it."""
        kept = self.data["osv"].get(vuln_id)
        if kept is None or not modified or kept.get("modified") != modified:
            self.misses += 1
            return None
        kept["used"] = time.time()
        self.hits += 1
        doc: dict[str, Any] = kept["doc"]
        return doc

    def set_vuln(self, vuln_id: str, modified: str, doc: dict[str, Any]) -> None:
        self.data["osv"][vuln_id] = {"modified": modified, "used": time.time(), "doc": doc}
        self.changed = True

    # -- KEV -------------------------------------------------------------

    def kev(self) -> dict[str, Any] | None:
        kept = self.data.get("kev")
        return kept if isinstance(kept, dict) and "ids" in kept and "at" in kept else None

    def set_kev(self, ids: list[str], etag: str, at: float) -> None:
        self.data["kev"] = {"ids": ids, "etag": etag, "at": at}
        self.changed = True

    # -- EPSS ------------------------------------------------------------

    def epss(self, cve: str, not_before: float) -> float | None:
        """The kept score (-1: FIRST has none), or None when it must be asked for."""
        kept = self.data["epss"].get(cve)
        if kept is None or kept[1] < not_before:
            return None
        return float(kept[0])

    def set_epss(self, scores: dict[str, float], at: float) -> None:
        for cve, score in scores.items():
            self.data["epss"][cve] = [score, at]
        self.changed = bool(scores) or self.changed

    # -- keeping ---------------------------------------------------------

    def save(self) -> None:
        """Write the file (atomically), without what nobody used for two weeks."""
        if self.path is None or not self.changed:
            return
        now = time.time()
        osv = {k: v for k, v in self.data["osv"].items() if now - v.get("used", 0) < UNUSED_AFTER}
        if len(osv) > MAX_ENTRIES:  # the most recently used ones stay
            newest = sorted(osv, key=lambda k: osv[k].get("used", 0), reverse=True)[:MAX_ENTRIES]
            osv = {k: osv[k] for k in newest}
        epss = {k: v for k, v in self.data["epss"].items() if now - v[1] < UNUSED_AFTER}
        self.data.update({"osv": osv, "epss": epss})
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, separators=(",", ":")))
            os.replace(tmp, self.path)
            self.changed = False
        except OSError as exc:
            log.warning("the vulnerability cache was not saved: %s", exc)
            with contextlib.suppress(OSError):
                self.path.with_suffix(".tmp").unlink()
