"""The firewall of a Proxmox VE system as a network source. Read only.

Every Proxmox system OpsTend uses is one such source, derived from the integration, like
a Linux router is derived from a machine OpsTend manages: nobody adds it separately. It
reads the rules of the datacenter, of each node and of each guest over the Proxmox VE API
(`/cluster/firewall`, `/nodes/{node}/firewall`, `/nodes/{node}/{qemu|lxc}/{vmid}/firewall`)
with the API token of the integration, which needs `Sys.Audit` and `VM.Audit` (see
`proxmox.firewall`). OpsTend changes nothing in this firewall.

Without the datacenter options nothing is known: the source then fails with the reason.
Any other part that cannot be read makes the firewall a gap; the rules read are kept.
"""

from __future__ import annotations

import httpx

from opstend.adapters.proxmox import Proxmox, ProxmoxError
from opstend.i18n import tr
from opstend.network.sources import Problem, Read, ReadOnly, SourceError, SourceSnapshot, problem_of
from opstend.proxmox import firewall

SOURCE = firewall.SOURCE


def problem(exc: BaseException) -> Problem:
    """What went wrong, from an error of the Proxmox API."""
    if isinstance(exc, ProxmoxError):
        return {401: Problem.SIGN_IN, 403: Problem.PERMISSION}.get(exc.status or 0, Problem.ANSWER)
    return problem_of(exc)


def problem_text(exc: BaseException) -> str:
    """Why a Proxmox system could not be read, in OpsTend's words (never its own)."""
    return {
        Problem.UNREACHABLE: tr("it does not answer"),
        Problem.SIGN_IN: tr("it refused OpsTend's API token"),
        Problem.PERMISSION: tr("OpsTend's API token may not read it"),
        Problem.CERTIFICATE: tr("its certificate is not the one OpsTend pinned"),
    }.get(problem(exc), tr("its answer was not understood"))


class ProxmoxFirewall(ReadOnly):
    """The Proxmox VE firewall of one cluster or single node (Proxmox VE API)."""

    type = SOURCE
    reads = frozenset({Read.FIREWALL})

    def __init__(self, pve: Proxmox, site: str = "default") -> None:
        self.pve = pve
        self.id = f"{SOURCE}:{pve.cluster}"
        self.name = pve.cluster
        self.site = site

    async def snapshot(self) -> SourceSnapshot:
        try:
            view = await firewall.read(self.pve)
        except (ProxmoxError, httpx.HTTPError, OSError, ValueError) as exc:
            # Only the problem: the device's own words never reach an answer.
            raise SourceError(problem(exc)) from exc
        rules, gaps = firewall.rules(view, self.id)
        incomplete = bool(view.gaps or gaps)
        return SourceSnapshot(firewall=rules, gaps=[Read.FIREWALL.value] if incomplete else [])
