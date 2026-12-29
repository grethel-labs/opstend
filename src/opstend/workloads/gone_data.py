"""An application's volumes are not on its host: lost, or only the disk not there (#1121).

"Lost" is only said when nothing else explains it: every file system the volumes are
expected on is mounted, and it is the same one as when the data was last seen. Whoever is
not sure says "unknown", and nothing is offered that would make empty data.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from opstend.adapters.runner import Runner
from opstend.workloads.backups import OPSTEND, missing_data
from opstend.workloads.models import Workload


@dataclass(frozen=True)
class Verdict:
    kind: str  # there | lost | disk | unknown
    names: list[str] = field(default_factory=list)  # the volumes that are not there
    mount: str = ""  # expected and not mounted
    id: str = ""  # of the file system under the volumes; kept while the data is there


async def _mounts(runner: Runner) -> dict[str, str]:
    result = await runner.run([OPSTEND, "storage-mounts"], check=False, timeout=90)
    lines = (result.stdout or "").strip().splitlines()
    try:
        found = json.loads(lines[-1]) if result.code == 0 and lines else {}
        return {k: str(found[k]) for k in ("state", "mount", "id")}
    except (ValueError, KeyError, TypeError):  # an earlier version does not know it
        return {"state": "unknown", "mount": "", "id": ""}


async def look(w: Workload, runner: Runner, known_id: str = "") -> Verdict:
    """What became of the volumes of `w`; `known_id` as an earlier look found it."""
    names = await missing_data(w, runner)
    host = await _mounts(runner)
    ident = host["id"]
    if not names:
        return Verdict("there", id=ident)
    if host["state"] == "missing":
        return Verdict("disk", names, mount=host["mount"])
    if host["state"] != "there":
        return Verdict("unknown", names)
    if known_id and ident != known_id:
        return Verdict("disk", names)
    return Verdict("lost", names, id=ident)
