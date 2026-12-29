"""SSH of an application that serves it only after its first setup on the web page.

Until then a check of that port cannot pass, so an installation does not ask for an answer
there. Whether the setup is open is read from the application itself; when that cannot be
read, the check stays strict. Once the setup is finished the port is checked, and the
application's page says so until it answers.
"""

from __future__ import annotations

from typing import Any

from opstend import i18n
from opstend.adapters.runner import Runner
from opstend.i18n import tr
from opstend.workloads.backends import backend_for
from opstend.workloads.clone_address import ANNOUNCE
from opstend.workloads.models import Workload


def hint() -> str:
    return tr("Finish the setup in the browser; after that OpsTend checks SSH.")


async def is_open(w: Workload, runner: Runner) -> bool:
    known = ANNOUNCE.get(w.adapter or "")
    if known is None:
        return False
    url = f"http://{known.service}:{known.setup_port}{known.setup_path}"
    res = await backend_for(w).probe_http(runner, w.network_name, url)
    return res.stdout.rpartition("\n")[2].strip() == "404"


async def _ssh_answers(w: Workload, runner: Runner) -> bool:
    known = ANNOUNCE[w.adapter or ""]
    res = await backend_for(w).probe_tcp(
        runner, w.network_name, known.service, known.port, write_out="%{http_code}"
    )
    return res.code in (0, 28, 49)  # as for an adapter's `tcp` check


async def look(w: Workload, doc: dict[str, Any], runner: Runner) -> dict[str, Any] | None:
    """The record of an application that waits for its setup, as it should be now; None
    when nothing changes."""
    if not doc.get("setup_open") or w.adapter not in ANNOUNCE:
        return None
    if await is_open(w, runner):
        said, waiting = hint(), True
    elif await _ssh_answers(w, runner):
        said, waiting = "", False
    else:
        said = tr(
            "SSH does not answer on port {port}, so cloning over SSH fails.",
            port=w.host_port(ANNOUNCE[w.adapter].port),
        )
        waiting = True
    new = i18n.with_text(doc, "message", said)
    if not waiting:
        new.pop("setup_open")
    return new if new != doc else None
